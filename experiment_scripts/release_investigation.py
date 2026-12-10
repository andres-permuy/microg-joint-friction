"""Offline figures and evidence tables for the December 9 A/B/C captures.

Uses workstation NumPy, SciPy and Matplotlib. No acquisition imports or serial access.
"""
import argparse
import csv
import hashlib
import json
from pathlib import Path
from statistics import linear_regression

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
from scipy.integrate import solve_ivp
from scipy.optimize import least_squares


A = 'friction_campaign_20261209T234832Z_15ad8c67'
B = 'research_campaign_20261210T025019Z_a2cfe894'
C = ('research_campaign_20261210T032540Z_25f68627',
     'research_campaign_20261210T033537Z_045289e8',
     'research_campaign_20261210T033612Z_26907a79')


def records(path):
    with path.open(newline='') as stream:
        return list(csv.DictReader(stream))


def table(path, rows):
    with path.open('x', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


def relocated(path, root):
    parts = Path(path).parts
    return root.joinpath(*parts[parts.index('results') + 1:])


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def release_plot(root, out):
    fig, axes = plt.subplots(4, 1, sharex=True, figsize=(9, 9), constrained_layout=True)
    summaries = []
    for checkpoint in C:
        for directory in sorted((root / checkpoint).glob('angle_*/*/manifest.json')):
            directory = directory.parent
            manifest = json.loads((directory / 'manifest.json').read_text())
            frames = records(directory / 'frames.csv')
            with (directory / 'events.jsonl').open() as events:
                ack = next(e for line in events if (e := json.loads(line))['kind'] == 'command_ack'
                           and e['raw'] == 0 and e['ack'])
            t0 = ack['end_s']
            window = [r for r in frames if -.1 <= float(r['encoder_time_s']) - t0 <= .8]
            ramp = [r for r in frames if r['phase'] == 'RELEASE' and int(r['reported_pwm']) > 0]
            last = ramp[-1]
            slope = linear_regression([float(r['pwm_time_s']) - t0 for r in ramp],
                                      [100 * int(r['reported_pwm']) / 32767 for r in ramp]).slope
            label = f"{manifest['fixed_duty_percent']}% · {directory.name.split('_')[-1]}"
            for ax, (clock, key, scale, unit) in zip(axes, [
                    ('pwm_time_s', 'reported_pwm', 100/32767, 'Applied PWM (%)'),
                    ('speed_time_s', 'reported_rpm', 1, 'Reported speed (RPM)'),
                    ('current_time_s', 'current_A', 1, 'Reported M1 current (A)'),
                    ('voltage_time_s', 'voltage_V', 1, 'Controller bus (V)')]):
                ax.plot([float(r[clock]) - t0 for r in window], [float(r[key])*scale for r in window],
                        label=label, alpha=.85, linewidth=1.2)
                ax.set_ylabel(unit)
            summaries.append(dict(capture=str(directory.relative_to(root)), outcome=manifest['outcome'],
                                  final_idle=manifest['final_idle_verified'], slope_pp_s=slope,
                                  last_positive_pwm=int(last['reported_pwm']),
                                  last_positive_pwm_current_a=float(last['current_A']),
                                  last_positive_pwm_current_s_after_ack=float(last['current_time_s'])-t0,
                                  last_positive_pwm_rpm=float(last['reported_rpm']),
                                  last_positive_pwm_status=hex(int(last['status_raw'])),
                                  frames_sha256=digest(directory/'frames.csv'),
                                  combined_sha256=digest(directory/'combined.csv'),
                                  events_sha256=digest(directory/'events.jsonl'),
                                  manifest_sha256=digest(directory/'manifest.json')))
    for ax in axes:
        ax.axvline(0, color='.4', linewidth=.8)
        ax.grid(alpha=.2)
    axes[0].legend(ncol=2)
    axes[2].axhline(-1.78, color='black', ls='--', lw=1, label='Host cutoff')
    axes[2].legend(loc='lower right', handles=[axes[2].lines[-1]])
    axes[-1].set_xlabel('Seconds from first acknowledged zero-duty command')
    fig.suptitle('Vertical fixture · three 20% releases end during the powered PWM ramp')
    fig.savefig(out/'release_traces.png', dpi=175)
    plt.close(fig)
    table(out/'release_captures.csv', summaries)


def breakaway_table(root, out):
    rows = []
    for name in (A, B, C[-1]):
        checkpoint = json.loads((root/name/'campaign.json').read_text())
        for trial in checkpoint['trials']:
            directory = relocated(trial['directory'], root)
            if digest(directory/'combined.csv') != trial['source_sha256']:
                raise ValueError(f'Checkpoint hash mismatch for {directory}')
            manifest = json.loads((directory/'manifest.json').read_text())
            screen = manifest['breakaway_screen']
            frames = records(directory/'frames.csv')
            frame = next(r for r in frames if r['phase'] == 'DRIVE' and float(r['time_s']) == screen['time_s'])
            with (directory/'events.jsonl').open() as stream:
                drive = next(e for line in stream if (e := json.loads(line))['kind'] == 'command_ack'
                             and e['raw'] > 0 and e['ack'])
            rows.append(dict(capture=str(directory.relative_to(root)), checkpoint=name,
                             sha256=trial['source_sha256'], orientation_deg=trial['orientation_deg'],
                             point=trial.get('point_id','legacy120'), command_percent=manifest['fixed_duty_percent'],
                             elapsed_from_drive_ack_s=float(frame['encoder_time_s'])-drive['end_s'],
                             counts=screen['displacement_counts'], pwm_percent=int(frame['reported_pwm'])*100/32767,
                             rolling_rpm=screen['rolling_rpm'], signed_reported_a=float(frame['current_A'])))
    table(out/'breakaway_proxies.csv', rows)
    selected = {row['capture'] for row in rows}
    candidates = {root/path/'manifest.json' for path in selected}
    for prefix in ('research_campaign_', 'friction_campaign_'):
        candidates.update(root.glob(prefix+'*/angle_*/*/manifest.json'))
    inventory = []
    for path in sorted(candidates):
        m = json.loads(path.read_text())
        capture = str(path.parent.relative_to(root))
        inventory.append(dict(capture=capture, plan_sha256=m.get('research_plan_sha256'),
                              point=(m.get('research_point') or {}).get('id'),
                              outcome=m['outcome'], reason=m.get('reason'),
                              final_idle=m.get('final_idle_verified'), in_selected_checkpoints=capture in selected,
                              manifest_sha256=digest(path), report_count=len(list(path.parent.glob('offline_model_*/report.json')))))
    table(out/'campaign_capture_inventory.csv', inventory)


def fit_quadratic_drag(model):
    # Same actual-time forward position samples and nuisance initial conditions as the native baseline.
    t = np.array([p['time_s'] for p in model['positions']])
    y = np.array([p['angle_rad'] for p in model['positions']])
    base = model['baseline']

    def trajectory(par):
        offset, speed, c, b, q = par
        def derivative(_, state):
            w = state[1]
            return (w, -c - b*w - q*w*abs(w))
        return solve_ivp(derivative, [0, t[-1]], [offset, speed], t_eval=t,
                         method='DOP853', rtol=1e-10, atol=1e-12).y

    start = [base['initial_angle_rad'], base['initial_omega_rad_s'], base['coulomb_rad_s2'],
             base['viscous_per_s'], 1.e-4]
    fit = least_squares(lambda par: trajectory(par)[0] - y, start, x_scale='jac',
                        bounds=([-np.inf, 0, 0, 0, 0], np.inf))
    position, speed = trajectory(fit.x)
    if not fit.success or min(speed) <= 0:
        raise ValueError('Quadratic fit failed forward/convergence checks')
    c, b, q = fit.x[2:]
    active = fit.active_mask.tolist()
    # The native baseline is also a feasible solution with q=0.
    base_position = np.array([p['baseline_rad'] for p in model['positions']])
    if np.mean((base_position-y)**2) < np.mean((position-y)**2):
        position = base_position
        c, b, q = base['coulomb_rad_s2'], base['viscous_per_s'], 0.0
        active = [0, 0, -1 if c == 0 else 0, -1 if b == 0 else 0, -1]
    result = dict(c_rad_s2=c, b_per_s=b, q_per_rad=q, position_rmse_rad=np.mean((position-y)**2)**.5,
                  active_bounds=active, baseline_rmse_rad=base['position_rmse_rad'],
                  stribeck_rmse_rad=(model['stribeck'] or {}).get('position_rmse_rad'), independent_releases=1)
    return result, y-position


def compare_drag(model, out):
    result, residual = fit_quadratic_drag(model)
    (out/'quadratic_comparison.json').write_text(json.dumps(result, indent=2)+'\n')
    return residual


def pilot_comparison(root, pilot, out):
    duty = json.loads((pilot/'manifest.json').read_text())['fixed_duty_percent']
    if duty == 3:
        trials = json.loads((root/B/'campaign.json').read_text())['trials']
        controls = [relocated(r['directory'], root) for r in trials
                    if r['point_id']=='plateau3' and r['orientation_deg']==0]
    else:
        controls = [f.parent for name in C for f in (root/name).glob('angle_*/*/manifest.json')
                    if json.loads(f.read_text())['fixed_duty_percent']==duty]
    if not controls:
        raise ValueError(f'No archived vertical {duty}% reference')
    fig, axes = plt.subplots(2, 1, sharex=True, figsize=(8,6), constrained_layout=True)
    summary = []
    for directory in [*controls, pilot]:
        m = json.loads((directory/'manifest.json').read_text())
        if m['fixed_duty_percent'] != duty or m['operator_orientation_deg'] != 0:
            raise ValueError(f'Expected a vertical {duty}% capture: {directory}')
        if directory == pilot and m['research_plan'].get('profile') != 'release-rate-1':
            raise ValueError('Expected a command-52 release plan')
        frames = records(directory/'frames.csv')
        with (directory/'events.jsonl').open() as stream:
            zero = next(e for line in stream if (e := json.loads(line))['kind']=='command_ack'
                        and e['raw']==0 and e['ack'])
        t0 = zero['end_s']
        ramp = [r for r in frames if r['phase']=='RELEASE' and int(r['reported_pwm'])>0]
        release = [r for r in frames if r['phase']=='RELEASE']
        first = next((r for r in release if int(r['reported_pwm'])==0), None)
        elapsed = [float(r['pwm_time_s'])-t0 for r in ramp]
        pwm = [100*int(r['reported_pwm'])/32767 for r in ramp]
        summary.append(dict(capture=str(directory.relative_to(root)), source_sha256=digest(directory/'combined.csv'),
                            positive_release_samples=len(ramp), pwm_slope_pp_s=linear_regression(elapsed,pwm).slope,
                            preceding_positive_ms=1000*elapsed[-1],
                            first_zero_ms=1000*(float(first['pwm_time_s'])-t0) if first else None,
                            first_zero_reported_rpm=first['reported_rpm'] if first else None,
                            first_zero_status=hex(int(first['status_raw'])) if first else None,
                            first_zero_reported_a=first['current_A'] if first else None,
                            min_reported_a=m['current_min_A'],
                            release_min_a=min(float(r['current_A']) for r in release),
                            voltage_min_v=m['voltage_min_V'], voltage_max_v=m['voltage_max_V'],
                            final_idle=m['final_idle_verified']))
        window = [r for r in frames if -.025 < float(r['pwm_time_s'])-t0 < duty/20+.07]
        for ax, clock, key, scale in [(axes[0],'pwm_time_s','reported_pwm',100/32767),
                                      (axes[1],'current_time_s','current_A',1)]:
            label = ('Command 52' if directory==pilot else 'Default')+' · '+directory.name.split('_')[-1]
            ax.plot([1000*(float(r[clock])-t0) for r in window], [scale*float(r[key]) for r in window],
                    marker='.', label=label, linewidth=1.2)
    for ax in axes:
        ax.axvline(0, color='.4', linewidth=.8)
        ax.grid(alpha=.2)
    axes[0].legend(fontsize=8)
    axes[0].set_ylabel('Applied PWM (%)')
    axes[1].set(ylabel='Reported M1 current (A)', xlabel='Milliseconds since zero ACK')
    fig.suptitle(f'Vertical {duty}% releases · historical battery and new bench-supply captures')
    stem = 'pilot_comparison' if duty==3 else f'pilot_comparison_{duty}pct'
    fig.savefig(out/(stem+'.png'), dpi=175)
    plt.close(fig)
    table(out/(stem+'.csv'), summary)


def held_out_loss(root, trials, out):
    """Score position-fit loss curves against deceleration on independent long190 repeats."""
    models = {}
    for r in trials:
        if r['point_id'] == 'long190' and r['orientation_deg'] == 0:
            report = json.loads(relocated(r['report'], root).read_text())
            if report['source_sha256'] != r['source_sha256']:
                raise ValueError('long190 report/source mismatch')
            models[Path(r['directory']).name] = report['model']
    lo = max(m['observed_speed_rpm'][0] for m in models.values())
    hi = min(m['observed_speed_rpm'][1] for m in models.values())
    edges = np.linspace(lo, hi, 11)
    scores = []
    for capture, held in models.items():
        data = [r for r in held['derivatives'] if lo <= r['speed_rpm'] <= hi]
        rpm = np.array([r['speed_rpm'] for r in data])
        observed = np.array([r['loss_rad_s2'] for r in data])
        bins = np.minimum(np.searchsorted(edges, rpm, side='right')-1, len(edges)-2)
        score = dict(held_out=capture, training_repeats=len(models)-1, common_min_rpm=lo,
                     common_max_rpm=hi, occupied_bins=len(np.unique(bins)))
        for policy in ('baseline', 'screened'):
            predictions = []
            for name, m in models.items():
                if name == capture:
                    continue
                nonlinear = policy == 'screened' and m['preference']=='stribeck_screening_preferred'
                key = 'stribeck_rad_s2' if nonlinear else 'baseline_rad_s2'
                predictions.append(np.interp(rpm, [r['speed_rpm'] for r in m['curve']],
                                             [r[key] for r in m['curve']]))
            error = np.mean(predictions, axis=0) - observed
            means = [error[bins==i].mean() for i in np.unique(bins)]
            score[policy+'_rmse_rad_s2'] = np.mean(np.square(means))**.5
        scores.append(score)
    table(out/'held_out_long190.csv', scores)


def science_plot(root, fit_dir, out):
    trial, = json.loads((fit_dir/'campaign.json').read_text())['trials']
    if trial['point_id'] != 'plateau500' or trial['source_sha256'] != json.loads(
            (root/C[-1]/'campaign.json').read_text())['trials'][0]['source_sha256']:
        raise ValueError('Supply the completed C pilot offline fit')
    report = json.loads(relocated(trial['report'], root).read_text())
    if report['source_sha256'] != trial['source_sha256']:
        raise ValueError('C pilot report/source mismatch')
    model = report['model']
    quadratic_residual = compare_drag(model, out)
    b_rows = json.loads((root/B/'campaign.json').read_text())['trials']
    held_out_loss(root, b_rows, out)
    curves = records(root/B/'common_domain_curves.csv')
    fig, grid = plt.subplots(3, 2, figsize=(11, 11), constrained_layout=True)
    proxies = records(out/'breakaway_proxies.csv')
    for angle in (0, 30, 60, 90):
        data = [r for r in curves if r['point_id']=='reference120' and int(r['orientation_deg'])==angle]
        x, y, sd = (np.array([float(r[k]) for r in data]) for k in ('speed_rpm','mean_mNm','sd_mNm'))
        ax = grid[0,0]
        line, = ax.plot(x, y, label=f'{angle}°')
        ax.fill_between(x, y-sd, y+sd, color=line.get_color(), alpha=.12)
        subset = [r for r in b_rows if r['orientation_deg']==angle]
        grid[1,0].scatter([r['pre_temp_c'] for r in subset], [r['post_temp_c'] for r in subset],
                          s=15, alpha=.65, label=f'{angle}°')
        grid[1,1].scatter([r['pre_orientation_deg']-angle for r in subset],
                          [r['post_orientation_deg']-angle for r in subset], s=15, alpha=.65)
        plateau = [r for r in subset if r['point_id']=='plateau3' and r['plateau_complete']]
        grid[2,0].scatter([angle for r in plateau], [r['plateau_mean_rpm'] for r in plateau], s=24)
        group = [r for r in proxies if r['checkpoint']==B and int(r['orientation_deg'])==angle]
        grid[2,1].scatter([float(r['elapsed_from_drive_ack_s'])*1000 for r in group],
                          [float(r['pwm_percent']) for r in group], s=16, alpha=.65)
    grid[0,0].set(title='B · reference120, mean ± sample SD (5 per angle)',
                  xlabel='Speed (RPM)', ylabel='Conditional net torque (mN m)')
    grid[0,0].legend(ncol=2, fontsize=8)
    positions = model['positions']
    t = [r['time_s'] for r in positions]
    for key, label in [('baseline_residual_rad','Coulomb + viscous'),('stribeck_residual_rad','Stribeck')]:
        grid[0,1].plot(t, [r[key] for r in positions], label=label)
    grid[0,1].plot(t, quadratic_residual, ls=':', label='Coulomb + viscous + quadratic')
    grid[0,1].set(title='C · one 500 RPM pilot, vertical', xlabel='Forward prefix time (s)',
                  ylabel='Observed − fitted position (rad)')
    grid[0,1].legend(fontsize=8)
    grid[1,0].set(title='B · motor surface temperature', xlabel='Preflight median (°C)',
                  ylabel='Post-standstill median (°C)')
    grid[1,1].set(title='B · stationary IMU angle minus fixture label',
                  xlabel='Preflight difference (°)', ylabel='Post-standstill difference (°)')
    grid[2,0].set(title='B · eight qualifying 3% plateaus', xlabel='Fixture label (°)',
                  ylabel='Plateau mean speed (RPM)', xticks=(0, 30, 60, 90))
    grid[2,1].set(title='B · first qualifying motion sample', xlabel='Time since drive ACK (ms)',
                  ylabel='Applied PWM (%)')
    for ax in grid.flat:
        ax.grid(alpha=.2)
    fig.savefig(out/'science_summary.png', dpi=175)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--results', type=Path, default=Path('results'))
    parser.add_argument('--fit', type=Path, required=True, help='C pilot research_offline_* directory')
    parser.add_argument('--output', type=Path, required=True, help='New derived directory')
    parser.add_argument('--pilot', type=Path, action='append', default=[],
                        help='Command-52 pilot capture with a recorded release. Repeat for different duties.')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    breakaway_table(args.results, args.output)
    release_plot(args.results, args.output)
    science_plot(args.results, args.fit, args.output)
    for pilot in args.pilot:
        pilot_comparison(args.results, pilot, args.output)


if __name__ == '__main__':
    main()
