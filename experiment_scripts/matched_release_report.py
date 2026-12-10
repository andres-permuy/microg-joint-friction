"""Offline diagnostics for a fitted command-52 campaign. No serial access."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
from statistics import linear_regression

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np

from experiment_scripts.release_investigation import digest, fit_quadratic_drag, records, table


def once_per_revolution(model):
    """First harmonic of interval speed residuals on full turns in a fixed 150–300 RPM band."""
    positions = model['positions']
    angle, fitted, time = (np.array([p[k] for p in positions])
                           for k in ('angle_rad','baseline_rad','time_s'))
    phase = (angle[1:]+angle[:-1])/2-angle[0]
    turns = np.floor(phase/(2*np.pi)).astype(int)
    dt = np.diff(time)
    predicted_rpm = np.diff(fitted)/dt*30/np.pi
    residual_rpm = np.diff(angle-fitted)/dt*30/np.pi
    harmonics = []
    for turn in np.unique(turns):
        idx = turns==turn
        if (turn+1)*2*np.pi > angle[-1]-angle[0] or idx.sum() < 10:
            continue
        if predicted_rpm[idx].min()<150 or predicted_rpm[idx].max()>300:
            continue
        design = np.column_stack((np.ones(idx.sum()),np.sin(phase[idx]),np.cos(phase[idx])))
        coefficients, _, rank, _ = np.linalg.lstsq(design,residual_rpm[idx],rcond=None)
        if rank==3:
            harmonics.append(coefficients[1:])
    return len(harmonics), float(np.linalg.norm(np.mean(harmonics,axis=0))) if harmonics else None


def audit_trial(row, data_root):
    capture = data_root.joinpath(*Path(row['directory']).parts[-3:])
    report_path = capture.joinpath(*Path(row['report']).parts[-2:])
    report = json.loads(report_path.read_text())
    manifest = json.loads((capture/'manifest.json').read_text())
    record_config = dict(plan_sha256=row['research_plan_sha256'],storage='direct-output')
    locator = capture.parent/'recording_storage.json'
    if locator.exists():
        record_config = json.loads(locator.read_text())['recording']
        archived = json.loads((capture.parent/'archive_sha256.json').read_text())
        for name, checksum in archived.items():
            if digest(capture.parent/name) != checksum:
                raise ValueError(f'Staged archive mismatch: {name}')
    encoded = json.dumps(record_config,sort_keys=True,separators=(',',':')).encode()
    storage_id = hashlib.sha256(encoded).hexdigest()
    if locator.exists() and (json.loads(locator.read_text())['recording_config_sha256']!=storage_id
                             or record_config['plan_sha256']!=row['research_plan_sha256']):
        raise ValueError(f'Storage configuration mismatch: {capture}')
    if not (digest(capture/'combined.csv') == row['source_sha256'] == report['source_sha256']
            and manifest['research_plan_sha256'] == row['research_plan_sha256']):
        raise ValueError(f'Source or plan mismatch: {capture}')
    frames = records(capture/'frames.csv')
    with (capture/'events.jsonl').open() as stream:
        commands = [e for line in stream if (e := json.loads(line))['kind'] == 'command_ack' and e['ack']]
    drive = next(e for e in commands if e['raw'] > 0)
    release = next(e for e in commands if e['raw'] == 0 and e['end_s'] > drive['end_s'])
    ramp = [f for f in frames if f['phase'] == 'RELEASE' and int(f['reported_pwm']) > 0]
    zero = next(f for f in frames if f['phase'] == 'RELEASE' and int(f['reported_pwm']) == 0)
    onset = manifest['breakaway_screen']
    first_motion = next(f for f in frames if f['phase'] == 'DRIVE' and float(f['time_s']) == onset['time_s'])
    quiet = [f for f in frames if f['phase']=='PREFLIGHT']
    driven = [f for f in frames if f['phase']=='DRIVE']
    quiet_high = max(int(f['unwrapped_count']) for f in quiet)
    first_index = next((i for i in range(len(driven)-2)
                        if all(int(f['unwrapped_count'])>quiet_high for f in driven[i:i+3])), None)
    metrics = dict(capture=str(capture.relative_to(data_root)), combined_sha256=row['source_sha256'],
                   storage=record_config['storage'], recording_config_sha256=storage_id,
                   events_sha256=digest(capture/'events.jsonl'), frames_sha256=digest(capture/'frames.csv'),
                   manifest_sha256=digest(capture/'manifest.json'), fit_sha256=digest(report_path),
                   point=row['point_id'], angle=row['orientation_deg'], terminal_idle=manifest['final_idle_verified'],
                   onset_after_drive_ack_ms=1000*(float(first_motion['encoder_time_s'])-drive['end_s']),
                   onset_counts=onset['displacement_counts'], onset_current_a=float(first_motion['current_A']),
                   onset_pwm_percent=100*int(first_motion['reported_pwm'])/32767,
                   ramp_pp_s=linear_regression([float(f['pwm_time_s']) for f in ramp],
                                               [100*int(f['reported_pwm'])/32767 for f in ramp]).slope
                             if len(ramp)>1 else None,
                   first_zero_ms=1000*(float(zero['pwm_time_s'])-release['end_s']),
                   first_persistent_count_prior_ms=None, first_persistent_count_ms=None,
                   first_persistent_count_current_a=None, first_persistent_count_pwm_percent=None,
                   min_current_a=manifest['current_min_A'], max_current_a=manifest['current_max_A'],
                   min_voltage_v=manifest['voltage_min_V'], max_voltage_v=manifest['voltage_max_V'],
                   status_words=' '.join(hex(v) for v in sorted({int(f['status_raw']) for f in frames})),
                   max_journal_ms=(manifest.get('slowest_journal_event') or {}).get('elapsed_ns',0)/1e6
                       if manifest.get('slowest_journal_event') else None,
                   max_combined_ms=row['max_combined_ms'], prefix_samples=report['prefix_samples'],
                   prefix_s=report['prefix_duration_s'], baseline_rmse_rad=row['baseline_rmse_rad'],
                   nonlinear_preferred=row['stribeck_preferred'], quadratic_error=None,
                   quadratic_rmse_rad=None, quadratic_c_rad_s2=None, quadratic_b_per_s=None, quadratic_q_per_rad=None,
                   harmonic_150_300_turns=0, harmonic_150_300_amplitude_rpm=None)
    if first_index is not None:
        first = driven[first_index]
        prior = driven[first_index-1] if first_index else quiet[-1]
        metrics.update(first_persistent_count_prior_ms=1000*(float(prior['encoder_time_s'])-drive['end_s']),
                       first_persistent_count_ms=1000*(float(first['encoder_time_s'])-drive['end_s']),
                       first_persistent_count_current_a=float(first['current_A']),
                       first_persistent_count_pwm_percent=100*int(first['reported_pwm'])/32767)
    model = report.get('model') or {}
    if model.get('baseline'):
        metrics['harmonic_150_300_turns'], metrics['harmonic_150_300_amplitude_rpm'] = once_per_revolution(model)
        try:
            q, _ = fit_quadratic_drag(model)
            metrics.update(quadratic_rmse_rad=q['position_rmse_rad'], quadratic_c_rad_s2=q['c_rad_s2'],
                           quadratic_b_per_s=q['b_per_s'], quadratic_q_per_rad=q['q_per_rad'])
        except (ValueError, RuntimeError) as error:
            metrics['quadratic_error'] = str(error)
    return metrics, model


def prediction_scores(group):
    """Leave one release out within a point and angle. Weight occupied RPM bins equally."""
    if len(group) < 2:
        return []
    low = max(m['observed_speed_rpm'][0] for _, m in group)
    high = min(m['observed_speed_rpm'][1] for _, m in group)
    if low >= high:
        return []
    edges = np.linspace(low, high, 11)
    scores = []
    for held, model in group:
        observations = [v for v in model['derivatives'] if low <= v['speed_rpm'] <= high]
        if not observations:
            continue
        rpm = np.array([v['speed_rpm'] for v in observations])
        w = rpm*np.pi/30
        observed = np.array([v['loss_rad_s2'] for v in observations])
        bins = np.minimum(np.searchsorted(edges, rpm, side='right')-1, len(edges)-2)
        score = dict(capture=held['capture'], point=held['point'], angle=held['angle'], train_n=len(group)-1,
                     common_low_rpm=low, common_high_rpm=high, occupied_bins=len(np.unique(bins)))
        for policy in ('baseline','screened','quadratic'):
            predictions = []
            for trial, fit in group:
                if trial is held:
                    continue
                if policy == 'quadratic':
                    if trial['quadratic_rmse_rad'] is None:
                        break
                    predictions.append(trial['quadratic_c_rad_s2']+trial['quadratic_b_per_s']*w+
                                       trial['quadratic_q_per_rad']*w*w)
                else:
                    key = 'stribeck_rad_s2' if policy=='screened' and trial['nonlinear_preferred'] else 'baseline_rad_s2'
                    predictions.append(np.interp(rpm,[v['speed_rpm'] for v in fit['curve']],
                                                 [v[key] for v in fit['curve']]))
            value = None
            if len(predictions) == len(group)-1:
                residual = np.mean(predictions,axis=0)-observed
                means = [residual[bins==i].mean() for i in np.unique(bins)]
                value = np.mean(np.square(means))**.5
            score[policy+'_rmse_rad_s2'] = value
        scores.append(score)
    return scores


def model_figure(fit, rows, scores, output):
    curves = records(fit/'common_domain_curves.csv')
    colors = {0:'#29547a',30:'#b05b2a',60:'#008372',90:'#8c436f'}
    fig, axes = plt.subplots(2,2,figsize=(11,8.5),constrained_layout=True)
    summaries = []
    for ax, point, nominal, anchor in zip(axes[0],('release500','release1000'),(500,1000),(250,600)):
        for angle, color in colors.items():
            curve = [r for r in curves if r['point_id']==point and int(r['orientation_deg'])==angle]
            if not curve:
                continue
            rpm, torque = (np.array([float(r[k]) for r in curve]) for k in ('speed_rpm','mean_mNm'))
            ax.plot(rpm, torque, color=color,label=f'{angle}°')
            if all(r['sd_mNm'] for r in curve):
                sd = np.array([float(r['sd_mNm']) for r in curve])
                ax.fill_between(rpm,torque-sd,torque+sd,color=color,alpha=.14)
            group = [r for r in rows if r['point_id']==point and r['orientation_deg']==angle
                     and r['baseline_present'] and r['orientation_verified_both']]
            summary = dict(point=point,angle=angle,releases=len(group),common_min_rpm=rpm.min(),common_max_rpm=rpm.max())
            for field in ('baseline_c_rad_s2','baseline_beta_per_s','coulomb_mNm','viscous_mNm_s_rad'):
                values = [r[field] for r in group]
                summary[field+'_mean'] = np.mean(values)
                summary[field+'_sd'] = np.std(values,ddof=1) if len(values)>1 else None
            supported = rpm.min() <= anchor <= rpm.max()
            values = [r['coulomb_mNm']+anchor*np.pi/30*r['viscous_mNm_s_rad'] for r in group] if supported else []
            summary.update(anchor_rpm=anchor, mean_at_anchor_mNm=np.mean(values) if values else None,
                           sd_at_anchor_mNm=np.std(values,ddof=1) if len(values)>1 else None)
            summaries.append(summary)
        ax.set(title=f'Nominal {nominal:,} RPM release', xlabel='Measured fit domain (RPM)',ylabel='Conditional net torque (mN m)')
        if ax.lines:
            ax.legend(ncol=2)
    for key,label,marker in (('screened','Screened Stribeck or baseline','o'),('quadratic','Coulomb + viscous + quadratic','x')):
        paired=[(r['baseline_rmse_rad_s2'],r[key+'_rmse_rad_s2']) for r in scores if r[key+'_rmse_rad_s2'] is not None]
        if paired:
            x,y=zip(*paired)
            axes[1,0].scatter(x,y,marker=marker,label=label,alpha=.7)
    if scores:
        hi=max(v for r in scores for k,v in r.items() if k.endswith('_rmse_rad_s2') and v is not None)
        axes[1,0].plot([0,hi],[0,hi],color='.45',ls='--',lw=1)
        axes[1,0].legend(fontsize=8)
    axes[1,0].set(title='Held-out release prediction',xlabel='Baseline binned loss RMSE (rad/s²)',ylabel='Alternative binned loss RMSE (rad/s²)')
    for angle,color in colors.items():
        for point,marker in (('release500','o'),('release1000','s')):
            group=[r for r in rows if r['orientation_deg']==angle and r['point_id']==point and r['stribeck_preferred']]
            axes[1,1].scatter([angle]*len(group),[r['stribeck_transition_rad_s']*30/np.pi for r in group],
                              color=color,marker=marker)
    axes[1,1].set(title='Transition estimates passing the native screen',xlabel='Fixture angle (°)',ylabel='Fitted transition speed (RPM)',
                  xticks=list(colors))
    axes[1,1].scatter([],[],color='.35',marker='o',label='500 RPM release')
    axes[1,1].scatter([],[],color='.35',marker='s',label='1,000 RPM release')
    axes[1,1].legend(fontsize=8)
    for ax in axes.flat:
        ax.grid(alpha=.2)
    fig.suptitle('Coastdown model comparison · shaded bands show between-release sample SD')
    fig.savefig(output/'matched_loss.png',dpi=180)
    plt.close(fig)
    if summaries:
        table(output/'coefficient_summary.csv',summaries)


def render(fit, data_root, output):
    checkpoint = json.loads((fit/'campaign.json').read_text())
    if checkpoint['status'] != 'offline_complete':
        raise ValueError('Supply a fitted research checkpoint')
    rows = checkpoint['trials']
    output.mkdir(parents=True, exist_ok=False)
    evidence = []
    groups = defaultdict(list)
    for row in rows:
        metrics, model = audit_trial(row, data_root)
        evidence.append(metrics)
        if row['orientation_verified_both'] and model.get('baseline'):
            groups[row['point_id'], row['orientation_deg']].append((metrics,model))
    table(output/'capture_evidence.csv', evidence)
    scores = [score for group in groups.values() for score in prediction_scores(group)]
    if scores:
        table(output/'held_out_loss.csv', scores)
    model_figure(fit, rows, scores, output)
    fig, axes = plt.subplots(2,3, figsize=(13,7.5), constrained_layout=True)
    for point, marker in zip(sorted({r['point_id'] for r in rows}), ('s','o')):
        rr = [r for r in rows if r['point_id']==point]
        for ax, x, y in ((axes[0,0],'orientation_deg','plateau_mean_rpm'),
                         (axes[0,1],'pre_temp_c','post_temp_c'),
                         (axes[0,2],'relative_start_phase_deg','baseline_c_rad_s2'),
                         (axes[1,0],'orientation_deg','drive_accel_residual_rms_g'),
                         (axes[1,1],'orientation_deg','drive_gyro_rms_deg_s')):
            good = [r for r in rr if r[x] is not None and r[y] is not None]
            ax.scatter([r[x] for r in good],[r[y] for r in good],marker=marker,label=point,alpha=.75)
        selected = [r for r in evidence if r['point']==point]
        axes[1,2].scatter([r['angle'] for r in selected],[r['onset_after_drive_ack_ms'] for r in selected],
                          marker=marker,alpha=.75)
    for ax, (x,y) in zip(axes.flat,(('Fixture (°)','Qualified plateau mean (RPM)'),
                                    ('Preflight surface median (°C)','Post-stop surface median (°C)'),
                                    ('Initial relative encoder phase (°)','Baseline constant loss (rad/s²)'),
                                    ('Fixture (°)','Drive accel residual RMS (g)'),
                                    ('Fixture (°)','Drive gyro RMS (°/s)'),
                                    ('Fixture (°)','Drive ACK to motion screen (ms)'))):
        ax.set(xlabel=x,ylabel=y)
        ax.grid(alpha=.2)
    axes[0,0].legend()
    fig.savefig(output/'matched_conditions.png',dpi=170)
    plt.close(fig)


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('fit', type=Path)
    parser.add_argument('--data-root', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args=parser.parse_args()
    render(args.fit,args.data_root,args.output)
