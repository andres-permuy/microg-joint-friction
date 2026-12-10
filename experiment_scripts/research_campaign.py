#!/usr/bin/env python3
"""Supervised research matrix, resumable across complete trials; offline summaries.
No automatic retries. Default is a hardware-free preview. All original raw files
are immutable. Use a fresh matrix for a changed thermistor mount or configuration.
"""
import argparse
import csv
from datetime import datetime, timezone
import hashlib
from functools import partial
import json
import math
import os
from pathlib import Path
import random
import shutil
import signal
from statistics import mean, median, stdev
import subprocess
import sys
import tempfile
import time
from uuid import uuid4
from experiment_scripts.research_trial import load_plan,validate_plan,digest
from experiment_scripts.combined_commissioning_v2 import configs,check_envelope
from src.imu import Imu


def finite(r,k):
    try:
        v=float(r[k]); return v if math.isfinite(v) else None
    except (KeyError,TypeError,ValueError): return None

def robust(values):
    if not values: return dict(n=0,median=None,mad=None,raw_min=None,raw_max=None,outliers=0)
    m=median(values); mad=median(abs(x-m) for x in values); limit=max(.5,5*1.4826*mad)
    return dict(n=len(values),median=m,mad=mad,raw_min=min(values),raw_max=max(values),outliers=sum(abs(x-m)>limit for x in values))

def vectors(rows,key):
    out=[]
    for r in rows:
        xyz=[finite(r,key+'_'+a) for a in 'xyz']
        if all(x is not None for x in xyz): out.append(xyz)
    return out

def stationary_imu(rows,imu):
    v=vectors(rows,'accel_g')
    if not v: return None,None
    avg=tuple(mean(x) for x in zip(*v))
    try: return imu.estimate_fixture_orientation(avg),avg
    except ValueError: return None,avg

def summarize_trial(directory,plan=None,angle=None,point=None):
    root=Path(directory).resolve(); m=json.loads((root/'manifest.json').read_text())
    if m.get('outcome')!='complete' or m.get('fault_latched') is not False or m.get('final_idle_verified') is not True or m.get('post_standstill_complete_time_s') is None or m.get('combined_errors') or m.get('combined_accepted')!=m.get('combined_attempts'): raise ValueError('Trial incomplete or faulted: '+str(root))
    if plan is not None and (m.get('research_plan')!=plan or m.get('research_plan_sha256')!=digest(plan) or m.get('research_point')!=point or m.get('operator_orientation_deg')!=angle): raise ValueError('Trial matrix mismatch')
    path=root/'combined.csv'; h=hashlib.sha256(path.read_bytes()).hexdigest()
    reports=sorted(root.glob('offline_model_*/report.json'),key=lambda p:p.stat().st_mtime_ns,reverse=True)
    if not reports: raise ValueError('Missing report: '+str(root))
    report=json.loads(reports[0].read_text())
    if report.get('source_sha256')!=h or report.get('source_outcome')!='complete': raise ValueError('Report/source mismatch')
    with path.open(newline='') as f: rows=list(csv.DictReader(f))
    rows=[r for r in rows if r.get('combined_accepted','').lower()=='true']
    if not rows: raise ValueError('No accepted combined frames')
    phases={k:[r for r in rows if r['phase']==k] for k in ('PREFLIGHT','DRIVE','RELEASE','COAST_CANDIDATE','TERMINAL_SETTLING','POST_STANDSTILL')}
    temps={k:robust([v for r in rr if (v:=finite(r,'temperature_c')) is not None]) for k,rr in phases.items()}
    imu=Imu(m['source_configs']['hardware'],m['source_configs']['calibration'])
    pre,ref=stationary_imu(phases['PREFLIGHT'],imu); post,_=stationary_imu(phases['POST_STANDSTILL'],imu)
    a=m['operator_orientation_deg']; quality=bool(pre and post and pre['matched_nominal_angle_deg']==a and post['matched_nominal_angle_deg']==a)
    model=report.get('model') or {}; b=model.get('baseline') or {}; s=model.get('stribeck') or {}; curve=model.get('curve') or []
    lo=min((x['speed_rpm'] for x in curve),default=None); hi=max((x['speed_rpm'] for x in curve),default=None)
    pretemp=temps['PREFLIGHT']['median']; posttemp=temps['POST_STANDSTILL']['median']
    drive=phases['DRIVE']; av=vectors(drive,'accel_g'); gv=vectors(drive,'gyro_deg_s')
    start=next((int(r['unwrapped_count']) for r in phases['PREFLIGHT'] if r.get('unwrapped_count')),None)
    liveplateau=m.get('live_plateau') or {}; nativeplateau=report.get('plateau') or {}
    plateau=nativeplateau if nativeplateau.get('state')=='complete' else {}
    window=[r for r in drive if plateau and plateau['measurement_start_s']<=float(r['encoder_time_s'])<=plateau['measurement_end_s']]
    current=[v for r in window if (v:=finite(r,'current_A')) is not None]
    # Raw signed current statistics only; no calibrated torque from current.
    row=dict(directory=str(root),source_sha256=h,report=str(reports[0]),config_sha256=digest(m['source_configs']),
        research_plan_sha256=m.get('research_plan_sha256'),thermistor_attachment=m.get('thermistor_attachment','legacy/unspecified'),orientation_deg=a,point_id=(m.get('research_point') or {}).get('id','legacy120'),
        mode=(m.get('research_point') or {}).get('mode','coast'),duty_percent=m.get('fixed_duty_percent'),target_rpm=m.get('target_release_rpm'),
        release_reason=m.get('reason'),drive_duration_s=float(drive[-1]['time_s'])-float(drive[0]['time_s']) if drive else None,initial_encoder_count=start,relative_start_phase_deg=None if start is None else (start%int(m['nominal_cpr']))*360/int(m['nominal_cpr']),
        pre_orientation_deg=pre['estimated_fixture_angle_deg'] if pre else None,post_orientation_deg=post['estimated_fixture_angle_deg'] if post else None,orientation_verified_both=quality,
        pre_temp_c=pretemp,drive_temp_c=temps['DRIVE']['median'],coast_temp_c=temps['COAST_CANDIDATE']['median'],post_temp_c=posttemp,
        temp_delta_c=None if pretemp is None or posttemp is None else posttemp-pretemp,drive_temp_mad_c=temps['DRIVE']['mad'],
        drive_temp_raw_min_c=temps['DRIVE']['raw_min'],drive_temp_raw_max_c=temps['DRIVE']['raw_max'],drive_temp_outliers=temps['DRIVE']['outliers'],
        drive_accel_residual_rms_g=math.sqrt(mean(sum((v[i]-ref[i])**2 for i in range(3)) for v in av)) if av and ref else None,
        drive_gyro_rms_deg_s=math.sqrt(mean(sum(x*x for x in v) for v in gv)) if gv else None,
        release_rolling_rpm=(m.get('release_start') or {}).get('rolling_rpm'),peak_rpm=m.get('peak_abs_rolling_rpm'),min_current_a=m.get('current_min_A'),missed_slots=m.get('missed_slots'),
        max_combined_ms=m.get('max_combined_ms'),max_host_midpoint_skew_ms=m.get('max_host_midpoint_skew_ms'),
        coast_samples=report.get('prefix_samples'),coast_duration_s=report.get('prefix_duration_s'),
        model_fit_deferred=bool(report.get('model_fit_deferred')),baseline_present=bool(b),stribeck_present=bool(s),stribeck_preferred=model.get('preference')=='stribeck_screening_preferred',stribeck_flags='; '.join(s.get('interpretation_flags',[])),stribeck_error=model.get('stribeck_error'),
        speed_min_rpm=lo,speed_max_rpm=hi,coulomb_mNm=None if b.get('equivalent_coulomb_nm') is None else b['equivalent_coulomb_nm']*1000,
        viscous_mNm_s_rad=None if b.get('equivalent_viscous_nm_s_rad') is None else b['equivalent_viscous_nm_s_rad']*1000,
        baseline_boundary_hit=b.get('boundary_hit'),baseline_c_rad_s2=b.get('coulomb_rad_s2'),baseline_beta_per_s=b.get('viscous_per_s'),baseline_rmse_rad=b.get('position_rmse_rad'),
        stribeck_transition_rad_s=s.get('transition_rad_s'),stribeck_c_rad_s2=s.get('coulomb_rad_s2'),stribeck_excess_rad_s2=s.get('excess_rad_s2'),stribeck_beta_per_s=s.get('viscous_per_s'),inertia_kg_m2=b.get('total_inertia_kg_m2'),plateau_complete=bool(plateau),live_plateau_complete=liveplateau.get('state')=='complete',
        plateau_speed_policy=m.get('plateau_speed_policy','legacy-rolling'),plateau_mean_rpm=plateau.get('mean_rpm'),plateau_sd_rpm=plateau.get('sd_rpm'),plateau_slope_rpm_s=plateau.get('slope_rpm_s'),plateau_current_mean_a=mean(current) if current else None,
        accepted_scientific_trial=report.get('accepted_scientific_trial',False),passive_coast_verified=report.get('passive_coast_verified',False))
    return row

def add(rows,row):
    if any(x['source_sha256']==row['source_sha256'] for x in rows): raise ValueError('Duplicate recording')
    if rows and rows[0]['config_sha256']!=row['config_sha256']: raise ValueError('Captured config changed')
    if rows and (rows[0].get('research_plan_sha256')!=row.get('research_plan_sha256') or rows[0].get('thermistor_attachment')!=row.get('thermistor_attachment')): raise ValueError('Plan or thermistor attachment changed; analyze as separate campaigns')
    rows.append(row)

def torque(row,rpm):
    if row['coulomb_mNm'] is None or row['viscous_mNm_s_rad'] is None or row['speed_min_rpm'] is None or not row['speed_min_rpm']<=rpm<=row['speed_max_rpm']: return None
    return row['coulomb_mNm']+row['viscous_mNm_s_rad']*rpm*math.pi/30

def regression(pairs):
    # Descriptive within-group regression only. No fabricated thermal effect
    # when observed temperature spread is too small or insufficient replicates.
    if len(pairs)<5: return None,'fewer than five independent trials'
    x,y=zip(*pairs); span=max(x)-min(x)
    if span<1: return None,'temperature span below 1 C (analysis screen)'
    mx,my=mean(x),mean(y); ss=sum((v-mx)**2 for v in x)
    slope=sum((a-mx)*(b-my) for a,b in pairs)/ss
    se=math.sqrt(sum((b-my-slope*(a-mx))**2 for a,b in pairs)/(len(x)-2)/ss)
    return dict(n=len(x),span_c=span,slope_per_c=slope,slope_se=se),None

def summaries(rows):
    groups=[]; curves=[]; thermal=[]
    for point in sorted({r['point_id'] for r in rows}):
        allrows=[r for r in rows if r['point_id']==point]
        eligible=[r for r in allrows if r['orientation_verified_both'] and r['baseline_present'] and r['coulomb_mNm'] is not None and r['viscous_mNm_s_rad'] is not None and r['speed_min_rpm'] is not None]
        lo=max((r['speed_min_rpm'] for r in eligible),default=None); hi=min((r['speed_max_rpm'] for r in eligible),default=None)
        for angle in sorted({r['orientation_deg'] for r in allrows}):
            rr=[r for r in allrows if r['orientation_deg']==angle]; ee=[r for r in eligible if r['orientation_deg']==angle]
            vals=[v for r in ee if (v:=torque(r,50)) is not None]
            groups.append(dict(point_id=point,orientation_deg=angle,completed=len(rr),models_deferred=sum(bool(r.get('model_fit_deferred')) for r in rr),orientation_verified=sum(r['orientation_verified_both'] for r in rr),baseline_count=len(ee),baseline_boundary_count=sum(bool(r.get('baseline_boundary_hit')) for r in ee),nonlinear_count=sum(r['stribeck_present'] for r in rr),preferred_count=sum(r['stribeck_preferred'] for r in rr),plateau_count=sum(r['plateau_complete'] for r in rr),mean_coast_s=mean(r['coast_duration_s'] for r in rr if r['coast_duration_s'] is not None) if any(r['coast_duration_s'] is not None for r in rr) else None,common_min_rpm=lo,common_max_rpm=hi,torque50_n=len(vals),torque50_mean_mNm=mean(vals) if vals else None,torque50_sd_mNm=stdev(vals) if len(vals)>1 else None))
            if ee and lo is not None and hi>lo:
                for i in range(101):
                    speed=lo+(hi-lo)*i/100; v=[torque(r,speed) for r in ee]; v=[x for x in v if x is not None]
                    if v: curves.append(dict(point_id=point,orientation_deg=angle,speed_rpm=speed,n=len(v),mean_mNm=mean(v),sd_mNm=stdev(v) if len(v)>1 else None))
            for temp_field in ('pre_temp_c','coast_temp_c'):
                for field in ('viscous_mNm_s_rad','torque50'):
                    pairs=[]
                    for r in ee:
                        t=r.get(temp_field); value=torque(r,50) if field=='torque50' else r[field]
                        if t is not None and value is not None: pairs.append((t,value))
                    fit,why=regression(pairs)
                    thermal.append(dict(point_id=point,orientation_deg=angle,temperature_field=temp_field,metric=field,n=len(pairs),baseline_boundary_count=sum(bool(r.get('baseline_boundary_hit')) for r in ee),span_c=fit['span_c'] if fit else (max(x for x,y in pairs)-min(x for x,y in pairs) if pairs else None),slope_per_c=fit['slope_per_c'] if fit else None,slope_se=fit['slope_se'] if fit else None,reason=why))
    return groups,curves,thermal

def nonlinear_curves(rows):
    out=[]
    for point in sorted({r['point_id'] for r in rows}):
        good=[r for r in rows if r['point_id']==point and r['orientation_verified_both'] and r['stribeck_preferred'] and all(r.get(k) is not None for k in ('inertia_kg_m2','stribeck_c_rad_s2','stribeck_excess_rad_s2','stribeck_beta_per_s','stribeck_transition_rad_s','speed_min_rpm','speed_max_rpm')) and r['stribeck_transition_rad_s']>0]
        if not good: continue
        lo=max(r['speed_min_rpm'] for r in good); hi=min(r['speed_max_rpm'] for r in good)
        if hi<=lo: continue
        for angle in sorted({r['orientation_deg'] for r in good}):
            g=[r for r in good if r['orientation_deg']==angle]
            for i in range(101):
                n=lo+(hi-lo)*i/100; w=n*math.pi/30
                v=[1000*r['inertia_kg_m2']*(r['stribeck_c_rad_s2']+r['stribeck_excess_rad_s2']*math.exp(-(w/r['stribeck_transition_rad_s'])**2)+r['stribeck_beta_per_s']*w) for r in g]
                out.append(dict(point_id=point,orientation_deg=angle,speed_rpm=n,n=len(v),mean_mNm=mean(v),sd_mNm=stdev(v) if len(v)>1 else None))
    return out

def table(root,name,rows):
    if not rows: return
    tmp=root/(name+'.tmp')
    with tmp.open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
    tmp.replace(root/name)

def plot_curves(root,curves,model='baseline'):
    # Dependency-free SVGs. Bands describe trial scatter, not calibrated uncertainty.
    colors={0:'#2563eb',30:'#059669',60:'#d97706',90:'#9333ea'}
    for point in sorted({r['point_id'] for r in curves}):
        rr=[r for r in curves if r['point_id']==point]; lo=min(r['speed_rpm'] for r in rr); hi=max(r['speed_rpm'] for r in rr)
        ymin=min(0,min(r['mean_mNm']-(r['sd_mNm'] or 0) for r in rr)); ymax=max(.01,max(r['mean_mNm']+(r['sd_mNm'] or 0) for r in rr))
        X=lambda x:80+650*(x-lo)/(hi-lo); Y=lambda y:390-320*(y-ymin)/(ymax-ymin)
        s=['<svg xmlns="http://www.w3.org/2000/svg" width="820" height="470" viewBox="0 0 820 470">','<rect width="820" height="470" fill="white"/>',f'<text x="80" y="28" font-size="18" font-family="sans-serif">{point}: conditional retarding torque</text>',f'<text x="80" y="48" font-size="12" font-family="sans-serif">{model.title()} fits; shaded sample SD; common measured domain only</text>']
        for i in range(6):
            y=ymin+(ymax-ymin)*i/5; x=lo+(hi-lo)*i/5
            s += [f'<path d="M80 {Y(y):.2f} H730" stroke="#ddd"/>',f'<text x="72" y="{Y(y)+4:.2f}" text-anchor="end" font-size="12">{y:.2f}</text>',f'<text x="{X(x):.2f}" y="409" text-anchor="middle" font-size="12">{x:.1f}</text>']
        for a in sorted({r['orientation_deg'] for r in rr}):
            g=[r for r in rr if r['orientation_deg']==a]; c=colors[a]
            if all(r['sd_mNm'] is not None for r in g):
                band=[(X(r['speed_rpm']),Y(r['mean_mNm']+r['sd_mNm'])) for r in g]+[(X(r['speed_rpm']),Y(r['mean_mNm']-r['sd_mNm'])) for r in reversed(g)]
                s.append('<polygon points="'+' '.join(f'{x:.2f},{y:.2f}' for x,y in band)+f'" fill="{c}" opacity=".15"/>')
            s.append('<polyline points="'+' '.join(f'{X(r["speed_rpm"]):.2f},{Y(r["mean_mNm"]):.2f}' for r in g)+f'" fill="none" stroke="{c}" stroke-width="2.5"/>')
            s.append(f'<text x="750" y="{90+a*.9}" fill="{c}" font-size="13">{a}°</text>')
        s+=['<path d="M80 70 V390 H730" fill="none" stroke="#333"/>','<text x="405" y="440" text-anchor="middle" font-size="14">Speed (RPM)</text>','<text transform="translate(19 230) rotate(-90)" text-anchor="middle" font-size="14">Conditional torque (mNm)</text>','</svg>']
        (root/f'curve_{model}_{point}.svg').write_text('\n'.join(s))

def save(root,plan,rows,attempts,status,reason=None):
    temp=root/'campaign.json.tmp';temp.write_text(json.dumps(dict(schema='research-matrix-1',plan=plan,plan_sha256=digest(plan),status=status,reason=reason,trials=rows,attempts=attempts,interpretation='Exploratory net retarding torque, surface temperature associations, no passivity/calibration certificate.'),indent=2,allow_nan=False)+'\n');temp.replace(root/'campaign.json')
    # Keep checkpoints lightweight; generate aggregate artifacts at a group
    # boundary or session end. Individual raw records/reports are unchanged.
    if status!='running':
        groups,curves,thermal=summaries(rows)
        table(root,'trials.csv',rows);table(root,'orientation_summary.csv',groups);table(root,'common_domain_curves.csv',curves);table(root,'thermal_associations.csv',thermal);plot_curves(root,curves)
        nonlinear=nonlinear_curves(rows);table(root,'preferred_nonlinear_curves.csv',nonlinear);plot_curves(root,nonlinear,'stribeck')

def schedule(plan,rows,pilot=False):
    rng=random.Random(plan['seed']); out=[]
    for a in plan['orientations']:
        have={p['id']:sum(r['orientation_deg']==a and r['point_id']==p['id'] for r in rows) for p in plan['points']}
        if pilot:
            if a==plan['orientations'][0]:
                out.extend((a,p,1) for p in plan['points'] if not have[p['id']])
            continue
        for i in range(1,max(p['trials'] for p in plan['points'])+1):
            block=[(a,p,i) for p in plan['points'] if i<=p['trials']];rng.shuffle(block)
            out.extend(j for j in block if i>have[j[1]['id']])
    return out

def selected_schedule(plan,rows,pilot=False,defer_points=()):
    """Filter pending jobs without changing the capture plan or counting them complete."""
    deferred=set(defer_points)
    unknown=deferred-{p['id'] for p in plan['points']}
    if unknown: raise ValueError('Unknown deferred point(s): '+', '.join(sorted(unknown)))
    if pilot and deferred: raise ValueError('Cannot defer a required pilot point')
    return [j for j in schedule(plan,rows,pilot) if j[1]['id'] not in deferred]

def sync_directory(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def archive_staged_trial(staged, destination):
    # Called only after the trial child exits. Keep the RAM copy on any error.
    pending = destination/'archive.pending'
    shutil.copytree(staged, pending)
    digests = {}
    for path in sorted(staged.rglob('*')):
        if path.is_file():
            relative = path.relative_to(staged)
            with path.open('rb') as source, (pending/relative).open('rb') as archived:
                checksum = hashlib.file_digest(source, 'sha256').hexdigest()
                if hashlib.file_digest(archived, 'sha256').hexdigest() != checksum:
                    raise OSError(f'Archive checksum mismatch for {relative}. RAM source: {staged}')
                os.fsync(archived.fileno())
            digests[str(relative)] = checksum
    for directory in sorted((d for d in pending.rglob('*') if d.is_dir()), reverse=True):
        sync_directory(directory)
    for item in pending.iterdir():
        target = destination/item.name
        if target.exists():
            raise FileExistsError(target)
        item.rename(target)
    pending.rmdir()
    with (destination/'archive_sha256.json').open('x') as file:
        json.dump(digests,file,indent=2)
        file.flush()
        os.fsync(file.fileno())
    sync_directory(destination)
    shutil.rmtree(staged)


def launch(root,plan,angle,point,index,stage_in_ram=False):
    dest=root/f'angle_{angle:02d}_{point["id"]}_{index:02d}';dest.mkdir()
    output = dest
    if stage_in_ram:
        output = Path(tempfile.mkdtemp(prefix='microg-trial-',dir='/dev/shm'))
        recording = dict(plan_sha256=digest(plan),storage='tmpfs-trial-archive-v1')
        locator = dict(recording=recording, recording_config_sha256=digest(recording), temporary_directory=str(output))
        with (dest/'recording_storage.json').open('x') as file:
            json.dump(locator,file,indent=2)
            file.flush()
            os.fsync(file.fileno())
        sync_directory(dest)
        sync_directory(root)
    cmd=[sys.executable,'-u','-m','experiment_scripts.research_trial','--run','--bench-qualified','--encoder-qualified','--plan',str(root/'plan.json'),'--point',point['id'],'--orientation-deg',str(angle),'--output',str(output)]
    with (dest/'console.log').open('w') as log:
        child=subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,start_new_session=True,text=True,bufsize=1,errors='replace')
        try:
            for line in child.stdout:
                log.write(line);log.flush()
                if line.startswith(('FAULT:','IDLE NOT VERIFIED','FAULT REMAINS','Results:','Offline analysis:')): print(line.rstrip(),flush=True)
            code=child.wait()
        except BaseException:
            if child.poll() is None:
                child.send_signal(signal.SIGINT)
                print('Interrupted: use independent stop. Do not start another trial.',file=sys.stderr,flush=True)
                try: child.wait(timeout=10)
                except subprocess.TimeoutExpired: print('Child still running; maintain independent stop.',file=sys.stderr)
            raise
        finally:
            child.stdout.close()
            if stage_in_ram and child.poll() is not None:
                archive_staged_trial(output,dest)
    dirs=list(dest.glob('combined_commissioning_*'))
    if code or len(dirs)!=1: raise RuntimeError(f'Trial failed ({code}); see {dest}/console.log. No retry.')
    return summarize_trial(dirs[0],plan,angle,point)

def run_campaign(root,plan,rows,attempts,launcher=launch,ask=input,sleep=time.sleep,pilot=False,defer_points=()):
    jobs=selected_schedule(plan,rows,pilot,defer_points)
    last_angle=None; save(root,plan,rows,attempts,'running')
    try:
        for job_index,(a,p,i) in enumerate(jobs):
            if a!=last_angle or pilot:
                print(f'Fixture {a}°; next point {p["id"]}: secure fixture, confirm standstill, encoder, independent stop and qualified envelope; remain at bench.',flush=True)
                while True:
                    answer=ask(f'READY {a} or NO: ').strip().upper()
                    if answer==f'READY {a}': break
                    if answer=='NO': raise RuntimeError('Operator declined')
                    print('No motion requested; enter exact angle or NO.')
                last_angle=a
            attempt=dict(orientation_deg=a,point_id=p['id'],index=i,status='started',directory=str(root/f'angle_{a:02d}_{p["id"]}_{i:02d}'));attempts.append(attempt);save(root,plan,rows,attempts,'running')
            print(f'{a}° {p["id"]} trial {i}/{p["trials"]}',flush=True)
            row=launcher(root,plan,a,p,i);add(rows,row);attempt['status']='complete';attempt['source_sha256']=row['source_sha256'];save(root,plan,rows,attempts,'running')
            model_status=('models deferred' if row.get('model_fit_deferred') else f'baseline {row["baseline_present"]}; Stribeck preferred {row["stribeck_preferred"]}')
            print(f'Complete: coast {row["coast_duration_s"]} s; {model_status}; plateau {row["plateau_complete"]}; surface {row["coast_temp_c"]} C',flush=True)
            if not row['orientation_verified_both']: raise RuntimeError('Post-stop orientation not verified; completed recording retained, review fixture before continuing')
            # Fixture movement only after child has exited and stop was verified.
            if job_index+1<len(jobs) and jobs[job_index+1][0]==a:
                sleep(plan['pause_s'])
            elif job_index+1<len(jobs):
                save(root,plan,rows,attempts,'orientation_complete')
        remaining=schedule(plan,rows)
        if pilot: save(root,plan,rows,attempts,'pilot_complete')
        elif remaining: save(root,plan,rows,attempts,'partial_deferred',f'{len(remaining)} outstanding trials; deferred point(s): '+', '.join(sorted(set(defer_points))))
        else: save(root,plan,rows,attempts,'complete')
    except BaseException as e:
        if attempts and attempts[-1]['status']=='started': attempts[-1]['status']='stopped';attempts[-1]['reason']=str(e)
        save(root,plan,rows,attempts,'stopped_no_retry',str(e));raise

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--plan',type=Path);p.add_argument('--resume',type=Path);p.add_argument('--existing',type=Path,nargs='+',default=[],help='Import completed research pilot trials matching the identical plan');p.add_argument('--run',action='store_true');p.add_argument('--pilot',action='store_true',help='First orientation only, one of each point, operator confirmation before every point');p.add_argument('--output',type=Path,default=Path('results'));p.add_argument('--analyze-existing',type=Path,nargs='+',help='Offline-only list of complete trial directories (including legacy Campaign A)')
    p.add_argument('--defer-point',action='append',default=[],help='Leave a named point outstanding in this session; does not change the plan, bypass faults, or retry. Repeat for multiple points.')
    p.add_argument('--stage-trial-in-ram', action='store_true',
                   help='Record the active trial in /dev/shm; after child exit verify and sync all files to the output disk before continuing.')
    a=p.parse_args();rows=[];attempts=[]
    if a.analyze_existing:
        if a.run or a.resume or a.plan or a.existing or a.pilot or a.defer_point:p.error('Offline analysis is a separate mode')
        plan={'schema':'offline-existing','interpretation':'Do not mix changed sensor attachment or configuration'}
        for d in a.analyze_existing:add(rows,summarize_trial(d))
    elif a.resume:
        old=json.loads((a.resume/'campaign.json').read_text());plan=old['plan'];validate_plan(plan,a.run)
        if digest(plan)!=old['plan_sha256'] or (a.plan and digest(load_plan(a.plan,a.run))!=digest(plan)):p.error('Plan changed since checkpoint')
        for r in old['trials']:
            pt=next(x for x in plan['points'] if x['id']==r['point_id']);new=summarize_trial(r['directory'],plan,r['orientation_deg'],pt)
            if new['source_sha256']!=r['source_sha256'] or new['config_sha256']!=r['config_sha256']:p.error('Checkpoint source changed')
            add(rows,new)
        attempts=old.get('attempts',[]);print('Imported completed trials only; prior fault evidence preserved.')
    else:
        if not a.plan:p.error('--plan or --resume required')
        try:plan=load_plan(a.plan,a.run)
        except (ValueError,KeyError,OSError) as e:p.error(str(e))
    if a.existing:
        if a.resume: p.error('Use either --existing or --resume')
        for d in a.existing:
            m=json.loads((d/'manifest.json').read_text());pt=next(x for x in plan['points'] if x['id']==(m.get('research_point') or {}).get('id'))
            angle=m['operator_orientation_deg']
            if angle not in plan['orientations']:p.error('Imported orientation outside plan')
            add(rows,summarize_trial(d,plan,angle,pt))
    if not a.analyze_existing:
        try: jobs=selected_schedule(plan,rows,a.pilot,a.defer_point)
        except ValueError as e:p.error(str(e))
        pending=schedule(plan,rows,a.pilot)
        print(f'{len(rows)} completed; {len(jobs)} remaining trials selected')
        if a.defer_point:print(f'{len(pending)-len(jobs)} deferred (still outstanding): '+', '.join(sorted(set(a.defer_point))))
        for angle in plan['orientations']:
            print(f'{angle}°: '+', '.join(f'{pt["id"]} {sum(j[0]==angle and j[1]["id"]==pt["id"] for j in jobs)} remaining' for pt in plan['points']))
        if not a.run:
            try:validate_plan(plan,True);print('Plan fields complete (not a hardware qualification).')
            except ValueError as e:print('Powered execution blocked:',e)
            print('PLAN ONLY. No hardware access.');return 0
        if not jobs:
            print('No selected pending trials. No hardware access.');return 0
        if not sys.stdin.isatty():p.error('Interactive terminal required')
        expanded=any(pt['target_rpm']>120 or pt['drive_s']>2.5 or pt['duty_percent']>4 for pt in plan['points']) or plan['envelope']['max_speed_rpm']>150
        if expanded and not a.pilot and schedule(plan,rows,True):p.error('Run the single-orientation --pilot first, review results, then --resume its checkpoint')
        cfg=configs();check_envelope(cfg)
        if rows and digest(cfg)!=rows[0]['config_sha256']:p.error('Current configuration differs from completed trials')
    root=a.output/('research_campaign_'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'_'+uuid4().hex[:8]);root.mkdir(parents=True)
    (root/'plan.json').write_text(json.dumps(plan,indent=2)+'\n');print('Campaign directory:',root,flush=True)
    if a.analyze_existing:save(root,plan,rows,attempts,'offline_complete');return 0
    try:run_campaign(root,plan,rows,attempts,launcher=partial(launch,stage_in_ram=True) if a.stage_trial_in_ram else launch,
                     pilot=a.pilot,defer_points=a.defer_point)
    except (Exception,KeyboardInterrupt) as e:print(f'Stopped: {e}. Independent stop and review; no automatic retry.',file=sys.stderr);return 1
    remaining=len(schedule(plan,rows))
    print(('Pilot complete' if a.pilot else 'Session complete; '+str(remaining)+' trials still outstanding' if remaining else 'Campaign complete')+':',root/'orientation_summary.csv');return 0

if __name__=='__main__':raise SystemExit(main())
