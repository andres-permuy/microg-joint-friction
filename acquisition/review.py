"""Repeatable offline overlap of a forward coast with its recorded phase window."""
import csv
import hashlib
import json
import math
from pathlib import Path
from statistics import median


def number(row, key):
    value = float(row[key])
    if not math.isfinite(value):
        raise ValueError(f'Invalid {key}')
    return value


def forward_prefix(rows, cfg, current_floor):
    # Matches the first contiguous candidate used in stribeck_testing's analyze_rows.
    last = idle_since = None
    started = False
    traj = cfg['analysis']['trajectory']
    idle = cfg['hardware']['roboclaw']['expected_idle_status']
    active = idle & ~0x01000000
    for row in rows:
        phase = row['phase']
        if phase in ('TERMINAL_SETTLING', 'POST_STANDSTILL', 'FAULT_OBSERVE', 'WINDOW_IDLE'):
            return
        if phase not in ('RELEASE','COAST_CANDIDATE'):
            if last is not None:
                return
            continue
        t = number(row,'encoder_time_s')
        status = int(row['status_raw'])
        if (row['combined_accepted'] != 'True' or status not in (idle, active)
            or (last is not None and not 0 < t-last <= traj['max_gap_s'])
            or number(row,'reported_rpm') < 0 or int(row['delta_count']) < 0
            or not 21.7 <= number(row,'voltage_V') <= 24.4
            or not current_floor <= number(row,'current_A') <= 1.78):
            return
        last = t
        if (status != idle or any(int(row[k]) for k in ('command_raw','reported_pwm','pwm_m2'))
            or any(abs(int(row[k])) > 5 for k in ('current_raw_ca','current_m2_raw_ca'))):
            if started or phase == 'COAST_CANDIDATE':
                return
            idle_since = None
            continue
        if idle_since is None:
            idle_since = t
        if phase != 'COAST_CANDIDATE':
            if started:
                return
            continue
        if (not row.get('rolling_rpm') or number(row,'rolling_rpm') < traj['min_rpm']
            or number(row,'reported_rpm') < traj['min_rpm']):
            return
        if t-idle_since >= cfg['control']['simulation']['freewheel_dwell_s']:
            started = True
            yield row


def review(directory, angle, *, rehearsal_duration=20):
    report, _, _ = review_samples(directory, angle, rehearsal_duration=rehearsal_duration)
    return report


def review_samples(directory, angle, *, rehearsal_duration=20):
    folder = Path(directory)
    file = folder/'combined.csv'
    with file.open(newline='') as stream:
        rows = list(csv.DictReader(stream))
    manifest_path = folder/'manifest.json'
    m = json.loads(manifest_path.read_text())
    if m.get('operator_orientation_deg') != angle or m.get('fixed_duty_percent') != 10:
        raise ValueError('Recording does not match this latch and 10% nominal 500 RPM pass')
    if (m.get('outcome') != 'complete' or m.get('fault_latched') is not False
        or m.get('final_idle_verified') is not True or not rows
        or not len(rows) == m.get('combined_attempts') == m.get('combined_accepted')
        or any(r['combined_accepted'] != 'True' for r in rows)):
        raise ValueError('Incomplete or faulted capture')
    pre = rows[0]
    if pre['phase'] != 'PREFLIGHT' or m['orientation_screen']['matched_nominal_angle_deg'] != angle:
        raise ValueError('Missing matched stationary fixture reference')
    t0 = number(pre,'encoder_time_s') - number(pre,'time_s')
    if 'phase_window' in m:
        window = m['phase_window']
        start, end = (number(window, k) for k in ('start_monotonic_s', 'end_monotonic_s'))
        environment = window['environment']
        max_g = window['max_specific_force_g']
        if environment not in ('ground_rehearsal','operator_cued_reduced_g') or (
                environment == 'operator_cued_reduced_g' and (max_g is None or not 0 < max_g < 1)):
            raise ValueError('Invalid recorded environment or specific-force band')
    else:
        start = number(pre,'encoder_time_s')
        end = start + rehearsal_duration
        environment, max_g = 'historical_1g_simulated_window', None
    if not 0 < end-start <= 20.000001:
        raise ValueError('Missing or invalid phase interval')
    cfg = m['source_configs']
    limits = m['current_cutoffs_A']
    if limits != [-1.78, 1.78]:
        raise ValueError('Unexpected captured current envelope')
    selected, forces = [], []
    for r in forward_prefix(rows, cfg, limits[0]):
        encoder = number(r,'encoder_time_s')
        sensor = number(r,'teensy_host_midpoint_ns') / 1e9
        if sensor < encoder or r['teensy_imu_valid'] != 'True':
            break
        if encoder < start:
            continue
        if max(sensor,encoder) >= end:
            break
        force = math.hypot(*(number(r,'accel_g_'+a) for a in 'xyz'))
        if max_g is not None and force > max_g:
            break
        forces.append(force)
        selected.append(r)
    duration = number(selected[-1],'encoder_time_s')-number(selected[0],'encoder_time_s') if selected else 0
    speeds = [number(r,'rolling_rpm') for r in selected]
    minimum = cfg['analysis']['friction']
    plateau = m.get('live_plateau') or {}
    usable = (plateau.get('state') == 'complete' and len(selected) >= minimum['min_samples']
              and duration >= minimum['min_duration_s'] and max(speeds)-min(speeds) >= minimum['min_speed_span_rpm'])
    stop = number(m,'post_standstill_complete_time_s') + t0
    report = dict(environment=environment, angle_deg=angle, usable_window=usable, eligible_samples=len(selected),
                eligible_duration_s=duration, eligible_encoder_bounds_s=[number(r,'encoder_time_s') for r in
                (selected[0],selected[-1])] if selected else [], window_bounds_monotonic_s=[start,end],
                stop_relative_to_window_start_s=stop-start, stop_inside_window=start <= stop <= end,
                plateau_mean_rpm=plateau.get('mean_rpm'), median_surface_c=median(number(r,'temperature_c') for r in selected) if selected else None,
                median_specific_force_g=median(forces) if forces else None,
                combined_sha256=hashlib.sha256(file.read_bytes()).hexdigest(),
                manifest_sha256=hashlib.sha256(manifest_path.read_bytes()).hexdigest())
    return report, selected, m
