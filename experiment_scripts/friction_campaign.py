#!/usr/bin/env python3
"""Supervised, bounded campaign using the existing single-trial runner.
Default is plan only. No settings writes, threshold changes, retries or speed
expansion. Stay at the apparatus; use independent stop for any abnormality.
"""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import signal
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from uuid import uuid4

ANGLES = (0, 90, 30, 60)
DUTY, TARGET = 4, 120


def read_trial(directory, angle=None):
    directory = Path(directory).resolve()
    m = json.loads((directory / 'manifest.json').read_text())
    a = m['operator_orientation_deg']
    if (a not in ANGLES or (angle is not None and a != angle)
            or m.get('fixed_duty_percent') != DUTY or m.get('target_release_rpm') != TARGET
            or m.get('experiment_policy') != 'fixed-duty-1.1'
            or m.get('revision') != '3.2-idle-speed-direction'):
        raise ValueError('Trial does not match campaign settings: ' + str(directory))
    if (m.get('outcome') != 'complete' or m.get('fault_latched') is not False
            or m.get('final_idle_verified') is not True
            or m.get('post_standstill_complete_time_s') is None
            or m.get('combined_errors') or m.get('combined_accepted') != m.get('combined_attempts')):
        raise ValueError('Trial did not complete cleanly: ' + str(directory))
    source_hash = hashlib.sha256((directory/'combined.csv').read_bytes()).hexdigest()
    reports = sorted(directory.glob('offline_model_*/report.json'), key=lambda p:p.stat().st_mtime_ns, reverse=True)
    if not reports:
        raise ValueError('Missing offline report: ' + str(directory))
    report = json.loads(reports[0].read_text())
    if report.get('source_sha256') != source_hash or report.get('source_outcome') != 'complete':
        raise ValueError('Report does not match source recording: ' + str(directory))
    model = report.get('model') or {}; b = model.get('baseline') or {}; curve = model.get('curve') or []
    lo = min((x['speed_rpm'] for x in curve), default=None)
    hi = max((x['speed_rpm'] for x in curve), default=None)
    torque = None
    if b and lo is not None and lo <= 50 <= hi and b.get('equivalent_coulomb_nm') is not None and b.get('equivalent_viscous_nm_s_rad') is not None:
        torque = 1000*(b['equivalent_coulomb_nm'] + b['equivalent_viscous_nm_s_rad']*50*math.pi/30)
    with (directory/'combined.csv').open(newline='') as f:
        frames = list(csv.DictReader(f))
    temps = [float(x['temperature_c']) for x in frames if x['phase']=='DRIVE' and x.get('temperature_c') not in (None,'')]
    start_count = next((int(x['unwrapped_count']) for x in frames if x['phase']=='PREFLIGHT' and x.get('unwrapped_count') not in (None,'')),None)
    return dict(directory=str(directory), source_sha256=source_hash, report=str(reports[0]), orientation_deg=a,
        estimated_orientation_deg=(m.get('orientation_screen') or {}).get('estimated_fixture_angle_deg'),
        initial_encoder_count=start_count, median_drive_temperature_c=statistics.median(temps) if temps else None,
        peak_rolling_rpm=m.get('peak_abs_rolling_rpm'), current_min_A=m.get('current_min_A'),
        coast_samples=m['coast_screen']['moving_samples'], coast_duration_s=m['coast_screen']['duration_s'],
        baseline_present=bool(b), stribeck_present=bool(model.get('stribeck')),
        stribeck_error=model.get('stribeck_error'), model_preference=model.get('preference'),
        stribeck_screening_preferred=model.get('preference')=='stribeck_screening_preferred',
        stribeck_flags='; '.join((model.get('stribeck') or {}).get('interpretation_flags',[])),
        speed_min_rpm=lo, speed_max_rpm=hi,
        coulomb_mNm=None if not b or b.get('equivalent_coulomb_nm') is None else b['equivalent_coulomb_nm']*1000,
        viscous_mNm_s_rad=None if not b or b.get('equivalent_viscous_nm_s_rad') is None else b['equivalent_viscous_nm_s_rad']*1000,
        conditional_torque_50rpm_mNm=torque, accepted_scientific_trial=report.get('accepted_scientific_trial',False),
        passive_coast_verified=report.get('passive_coast_verified',False),
        config_sha256=hashlib.sha256(json.dumps(m['source_configs'],sort_keys=True).encode()).hexdigest())


def add_trial(rows, row):
    if any(x['source_sha256']==row['source_sha256'] for x in rows):
        raise ValueError('Duplicate source recording')
    if rows and rows[0]['config_sha256'] != row['config_sha256']:
        raise ValueError('Configuration changed; do not mix campaigns')
    rows.append(row)


def load_checkpoint(root):
    """Revalidate only recorded completed trials; never reuse failed attempts.

    Resume into a fresh directory, leaving the old campaign and fault evidence intact.
    """
    checkpoint = json.loads((Path(root)/'campaign.json').read_text())
    if checkpoint.get('duty_percent') != DUTY or checkpoint.get('target_rpm') != TARGET:
        raise ValueError('Checkpoint operating point differs from this campaign')
    rows = []
    for saved in checkpoint['trials']:
        row = read_trial(saved['directory'], saved['orientation_deg'])
        for key in ('source_sha256','config_sha256'):
            if row[key] != saved[key]:
                raise ValueError('Checkpoint recording/configuration changed: '+saved['directory'])
        add_trial(rows,row)
    return rows


def write_summary(root, rows, status, reason=None):
    groups = []
    for a in ANGLES:
        group = [x for x in rows if x['orientation_deg']==a]
        values = [x['conditional_torque_50rpm_mNm'] for x in group if x['conditional_torque_50rpm_mNm'] is not None]
        groups.append(dict(orientation_deg=a, completed=len(group), baseline_fits=sum(x['baseline_present'] for x in group),
            stribeck_fits=sum(x['stribeck_present'] for x in group),
            stribeck_screening_preferred=sum(bool(x.get('stribeck_screening_preferred')) for x in group), torque_50rpm_n=len(values),
            conditional_mean_mNm=statistics.mean(values) if values else None,
            sample_sd_mNm=statistics.stdev(values) if len(values)>1 else None))
    for name, data in [('trials.csv',rows),('orientation_summary.csv',groups)]:
        if data:
            tmp=root/(name+'.tmp')
            with tmp.open('w',newline='') as f:
                w=csv.DictWriter(f,fieldnames=list(data[0])); w.writeheader(); w.writerows(data)
            tmp.replace(root/name)
    tmp=root/'campaign.json.tmp'
    tmp.write_text(json.dumps(dict(status=status, stop_reason=reason, duty_percent=DUTY, target_rpm=TARGET,
        interpretation='Exploratory conditional retarding torque, sample SD; no extrapolation at 50 RPM; not validated friction',trials=rows,orientations=groups),indent=2,allow_nan=False)+'\n')
    tmp.replace(root/'campaign.json')


def launch_trial(root, angle, index):
    dest=root/f'angle_{angle:02d}_trial_{index:02d}'
    dest.mkdir()
    command=[sys.executable,'-u','-m','experiment_scripts.friction_experiment','--run','--bench-qualified','--encoder-qualified',
             '--orientation-deg',str(angle),'--duty-percent',str(DUTY),'--target-rpm',str(TARGET),'--output',str(dest)]
    with (dest/'console.log').open('w') as log:
        child=subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,start_new_session=True,
                               text=True,bufsize=1,errors='replace')
        try:
            for line in child.stdout:
                log.write(line); log.flush()
                if line.startswith(('FAULT:', 'IDLE NOT VERIFIED', 'FAULT REMAINS', 'Results:', 'Offline analysis:')):
                    print(line.rstrip(),flush=True)
            code=child.wait()
        except BaseException:
            # Child handles SIGINT with its existing stop path. Never rearm.
            if child.poll() is None:
                child.send_signal(signal.SIGINT)
                print('Interrupted. Use independent stop now. No more trials.',file=sys.stderr,flush=True)
                try: child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    print('Child has not exited; maintain independent stop. Do not launch another experiment.',file=sys.stderr)
            raise
        finally:
            child.stdout.close()
    if code:
        reason='unknown child failure'
        manifests=list(dest.glob('combined_commissioning_*/manifest.json'))
        if len(manifests)==1:
            try:
                m=json.loads(manifests[0].read_text())
                reason=(f'{m.get("reason")}; minimum current {m.get("current_min_A")} A; '
                        f'final idle verified={m.get("final_idle_verified")}')
            except (OSError,ValueError): pass
        raise RuntimeError(f'Trial exited {code}: {reason}. Log: {dest / "console.log"}. Use independent stop; no retry.')
    dirs=list(dest.glob('combined_commissioning_*'))
    if len(dirs)!=1:
        raise RuntimeError('Expected exactly one new recording: '+str(dest))
    return read_trial(dirs[0],angle)


def run_campaign(root, rows, orientations, trials, pause, launch=launch_trial, ask=input, sleep=time.sleep):
    write_summary(root,rows,'running')
    try:
        for angle in orientations:
            have=sum(r['orientation_deg']==angle for r in rows)
            if have>=trials: continue
            print(f'\n{angle} degrees: {trials-have} remaining trial(s). Secure fixture, verify actual standstill, M1 feedback, independent stop and qualified electrical/mechanical envelope. Stay at bench throughout. Ctrl-C cancels; never retry a fault automatically.',flush=True)
            answer=ask(f'Type READY {angle} to authorize this supervised group (or NO to stop): ').strip().upper()
            while answer=='READY':
                print(f'Include the angle to confirm: READY {angle}. No motion has been commanded.',flush=True)
                answer=ask(f'Type READY {angle} or NO: ').strip().upper()
            if answer!=f'READY {angle}':
                raise RuntimeError('Operator did not authorize orientation')
            for i in range(have+1,trials+1):
                print(f'Running {angle} deg, trial {i}/{trials} ...',flush=True)
                row=launch(root,angle,i); add_trial(rows,row)
                write_summary(root,rows,'running')
                print(f'Complete: coast {row["coast_duration_s"]:.3f} s; min current {row["current_min_A"]} A; baseline {row["baseline_present"]}; nonlinear fit {row["stribeck_present"]}; preferred by screening {row.get("stribeck_screening_preferred",False)}',flush=True)
                if i<trials: sleep(pause)
        write_summary(root,rows,'complete')
    except BaseException as exc:
        write_summary(root,rows,'stopped_no_retry',f'{type(exc).__name__}: {exc}')
        raise


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run',action='store_true',help='Authorize supervised campaign, with per-orientation confirmation')
    reuse=p.add_mutually_exclusive_group()
    reuse.add_argument('--existing',type=Path,nargs='+',default=[],help='Explicit completed matching trial directories to reuse')
    reuse.add_argument('--resume',type=Path,help='Import completed trials from prior campaign into a fresh campaign; review any fault before authorizing motion')
    p.add_argument('--orientations',type=int,nargs='+',choices=ANGLES,default=list(ANGLES))
    p.add_argument('--trials',type=int,choices=range(1,11),default=3,metavar='1..10')
    p.add_argument('--pause-s',type=float,default=5)
    p.add_argument('--output',type=Path,default=Path('results'))
    args=p.parse_args()
    if not math.isfinite(args.pause_s) or args.pause_s<5 or len(set(args.orientations))!=len(args.orientations):
        p.error('Pause must be at least 5 s; orientations must be unique')
    rows=load_checkpoint(args.resume) if args.resume else []
    for directory in args.existing: add_trial(rows,read_trial(directory))
    if args.resume:
        print('Loaded completed trials only. Prior fault evidence is unchanged; review any fault before authorizing a new group.')
    print(f'Campaign: {DUTY}% duty, {TARGET} RPM target, {args.trials} completed trials/orientation. No limit changes.')
    for a in args.orientations:
        n=sum(r['orientation_deg']==a for r in rows)
        print(f'  {a:2d} deg: {n} existing, {max(0,args.trials-n)} new')
    if not args.run:
        print('PLAN ONLY. No hardware access. Add --run to start supervised acquisition.'); return 0
    if not sys.stdin.isatty(): p.error('Interactive terminal required for supervised execution')
    root=args.output/('friction_campaign_'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'_'+uuid4().hex[:8])
    root.mkdir(parents=True,exist_ok=False)
    print('Campaign directory:',root,flush=True)
    try: run_campaign(root,rows,args.orientations,args.trials,args.pause_s)
    except (Exception,KeyboardInterrupt) as e:
        print(f'Campaign stopped: {e}. No automatic retry. Review results and confirm safe stop.',file=sys.stderr); return 1
    print('Campaign complete:',root/'orientation_summary.csv'); return 0


if __name__=='__main__': raise SystemExit(main())
