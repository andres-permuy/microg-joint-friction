"""Ground metrology and one-at-a-time matched low-speed or thermal trials."""
import argparse
import csv
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
from uuid import uuid4


SCRIPTS = Path(__file__).resolve().parent
METROLOGY = ('encoder', 'inertia', 'breakaway', 'electrical')


def value(row, key, *, positive=False):
    x = float(row[key])
    if not math.isfinite(x) or (positive and x <= 0):
        raise ValueError(f'Invalid {key}')
    return x


def calculate(kind, rows):
    if kind not in METROLOGY or not rows or any(not r['source'].strip() for r in rows):
        raise ValueError('Document the measurement source on every row')
    if kind == 'inertia':
        names = [r['component'].strip().lower() for r in rows]
        if 'rotor' not in names or len(names) < 2 or len(set(names)) != len(rows) or '' in names:
            raise ValueError('Identify the rotor and each non-overlapping external component once')
        uncertainties = [value(r,'u_kg_m2') if r.get('u_kg_m2','').strip() else None for r in rows]
        if any(x is not None and x < 0 for x in uncertainties):
            raise ValueError('Negative inertia uncertainty')
        return dict(total_kg_m2=sum(value(r,'shaft_axis_kg_m2',positive=True) for r in rows),
                    independent_standard_uncertainty_kg_m2=math.hypot(*uncertainties) if None not in uncertainties else None)
    results = []
    for row in rows:
        if kind == 'encoder':
            turns = value(row,'signed_turns')
            if turns == 0 or not turns.is_integer():
                raise ValueError('Use a nonzero signed integer number of independently indexed turns')
            start, end = int(row['start_count']), int(row['end_count'])
            delta = (end-start+2**31) % 2**32 - 2**31
            scale = delta/turns
            result = dict(signed_counts_per_revolution=scale, direction_matches=(scale > 0), delta_from_nominal=scale-2000)
        elif kind == 'breakaway':
            arm = value(row,'perpendicular_arm_m',positive=True)
            lo,hi = value(row,'last_rest_force_n'), value(row,'first_motion_force_n')
            if not 0 <= lo <= hi or row['direction'] not in ('forward','reverse'):
                raise ValueError('Use tare-corrected force magnitudes bracketing onset and a signed test direction')
            result = dict(orientation_deg=int(row['angle_deg']),direction=row['direction'],
                          observed_onset_bracket_nm=[lo*arm,hi*arm], surface_c=value(row,'surface_c'))
            if result['orientation_deg'] not in (0,30,60,90):
                raise ValueError('Unknown fixture angle')
        else:
            # The inputs are independently established bounds over the same eligible coast.
            bound = value(row,'max_abs_armature_a')
            error = value(row,'current_error_bound_a')
            kt = value(row,'torque_constant_upper_nm_a',positive=True)
            if (min(bound,error) < 0 or not re.fullmatch(r'[0-9a-fA-F]{64}',row['capture_sha256'])
                or not row['coast_interval'].strip()):
                raise ValueError('Identify the covered coast interval and a nonnegative calibrated current bound')
            result = dict(electromagnetic_torque_upper_nm=(bound+error)*kt,
                          capture_sha256=row['capture_sha256'],coast_interval=row['coast_interval'])
        results.append(dict(source=row['source'], **result))
    return results


def bench_plan(kind, angle, operator=None, authority=None):
    from experiment_scripts.research_trial import validate_plan
    low = kind == 'low-speed'
    source = 'release_rate_3pct_single_20261210.json' if low else 'release_rate_matched_24_timed_20261210.json'
    plan = json.loads((SCRIPTS/'plans'/source).read_text())
    point = dict(plan['points'][0], trials=1)
    limit = point.get('max_speed_rpm', plan['envelope']['max_speed_rpm'])
    plan['orientations'], plan['points'] = [angle], [point]
    plan['capture_timing_policy'] = 'defer-cyclic-gc-v1'
    plan['supply_description'] = 'Kungber 20 V supply upstream of boost, S5-controlled 10 ohm clamp; numeric supply current limit unknown.'
    ref = json.loads((SCRIPTS/'plans/release_rate_matched_24_timed_20261210.json').read_text())['envelope']
    plan['envelope'].update(qualified_by=operator, qualification_reference=authority,
                            current_limit_reference=ref['current_limit_reference'], ramp_reference=ref['ramp_reference'],
                            max_duty_percent=point['duty_percent'],max_speed_rpm=limit,max_drive_s=point['drive_s'])
    validate_plan(plan, live=bool(operator and authority))
    return plan


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='kind',required=True)
    for kind in METROLOGY:
        sub.add_parser(kind).add_argument('measurements',type=Path)
    for kind in ('low-speed','thermal-reference'):
        cmd = sub.add_parser(kind)
        cmd.add_argument('--angle',type=int,required=True,choices=(0,30,60,90))
        cmd.add_argument('--block',required=True,help='Physical repeat or stabilized temperature block identifier')
        cmd.add_argument('--output',type=Path,default=Path('results/bench_characterization'))
        cmd.add_argument('--run',action='store_true')
    a = p.parse_args(argv)
    if a.kind in METROLOGY:
        with a.measurements.open(newline='') as f:
            rows = list(csv.DictReader(f))
        print(json.dumps(dict(method=a.kind,inputs=rows,result=calculate(a.kind,rows)),indent=2,allow_nan=False))
        return 0
    if not a.block.strip():
        p.error('Specify the repeat or thermal block')
    plan = bench_plan(a.kind,a.angle)
    print(json.dumps(dict(point=plan['points'][0],angle=a.angle,block=a.block,envelope=plan['envelope']),indent=2))
    if not a.run:
        return 0
    import sys
    if not sys.stdin.isatty():
        p.error('A powered trial requires the attended operator terminal')
    print('One separately authorized trial. Confirm stationary wheel, secured guard and latch, encoder, supply and reachable independent stop.')
    operator = input('Operator: ').strip()
    authority = input('Authorization reference for this single attempt: ').strip()
    if not operator or not authority or input(f'Enter READY {a.angle}: ').strip() != f'READY {a.angle}':
        return 1
    plan = bench_plan(a.kind,a.angle,operator,authority)
    from experiment_scripts.research_campaign import launch
    root = a.output / (a.kind+'_'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'_'+uuid4().hex[:8])
    root.mkdir(parents=True)
    (root/'plan.json').write_text(json.dumps(plan,indent=2))
    (root/'block.json').write_text(json.dumps(dict(block=a.block,kind=a.kind,orientation_deg=a.angle)))
    result = launch(root,plan,a.angle,plan['points'][0],1,stage_in_ram=True)
    (root/'result.json').write_text(json.dumps(result,indent=2,allow_nan=False))
    print(root)
    return 0 if result['orientation_verified_both'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
