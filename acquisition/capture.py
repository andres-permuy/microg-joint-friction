"""Capture one selected pass, then archive all records after closing both devices."""
import importlib.metadata
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import tempfile
from copy import deepcopy

from acquisition import motor, onset
from acquisition.combined import configs, check_envelope, export_combined, SENSOR_TIMEOUT_S
from acquisition.storage import archive_staged_trial, sync_directory
from acquisition.window import Window, WindowRun
from src.teensy_interface import TeensyInterface


DEVICE_LOCK = '\0microg-parabola-acquisition'
ROOT = Path(__file__).resolve().parents[1]


def write_record(path, data):
    with path.open('x') as file:
        json.dump(data, file, indent=2, allow_nan=False)
        file.write('\n')
        file.flush()
        os.fsync(file.fileno())


def capture(slot, primary, angle, output, max_g, operator, *, kind="coast"):
    from basicmicro import Basicmicro
    if importlib.metadata.version('basicmicro') != '2.0.10':
        raise ValueError('Expected BasicMicro 2.0.10')
    cfg = configs()
    check_envelope(cfg)
    window = Window(max_g)
    plan = json.loads((ROOT / 'config' / 'release500.json').read_text())
    plan['envelope']['qualified_by'] = operator
    plan['envelope']['qualification_reference'] = f'One operator-confirmed pass {slot}, primary {primary}, latch {angle}'
    point = plan['points'][0]
    limits = plan['envelope']
    if (point != dict(id='release500', mode='plateau', duty_percent=10, target_rpm=650,
                      drive_s=15, trials=1, max_speed_rpm=750)
        or plan['points'] != [point] or plan['release_accel_raw_s'] != 32768
        or plan.get('capture_timing_policy') != 'defer-cyclic-gc-v1'
        or (limits['max_duty_percent'], limits['max_speed_rpm'], limits['max_drive_s'],
            limits['max_surface_temp_c'], limits['min_reported_current_a']) != (10,750,15,40,-1.78)):
        raise ValueError('Configuration differs from the matched 500 RPM pass')
    run_class = WindowRun
    if kind == onset.KIND:
        if onset.ANGLES.get(primary) != angle or (slot != primary and slot not in (18,19,20)):
            raise ValueError('Onset slot or angle mismatch')
        plan = onset.onset_plan(plan)
        point = plan['points'][0]
        run_class = onset.OnsetRun
    elif kind != 'coast':
        raise ValueError('Unknown experiment kind')
    mode = 'ground' if max_g is None else 'reduced-g'
    root = output.resolve() / mode
    root.mkdir(parents=True, exist_ok=True)
    dest = root / f'pass_{slot:02d}'
    try:
        revision = subprocess.check_output(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        revision = None
    with socket.socket(socket.AF_UNIX) as owner:
        owner.bind(DEVICE_LOCK)  # Pi-wide single owner for this launcher.
        dest.mkdir()  # Reserve once, also after an interrupted pass.
        tmp = Path(tempfile.mkdtemp(prefix='microg-pass-', dir='/dev/shm'))
        write_record(dest / 'attempt.json', dict(slot=slot, primary=primary, angle_deg=angle,
                     mode=mode, operator=operator, temporary_directory=str(tmp), revision=revision))
        sync_directory(dest)
        sync_directory(root)
        print(f'Pass {slot}: durable record {dest}; active RAM recording {tmp}', flush=True)
        journal = motor.Journal(tmp / 'capture')
        run = None
        manifest = {'outcome':'fault', 'final_idle_verified':False, 'fault_latched':True}
        signals = (signal.SIGTERM, signal.SIGHUP)
        old = {sig: signal.getsignal(sig) for sig in signals}
        def interrupt(signum, frame):
            raise KeyboardInterrupt(f'signal {signum}')
        for sig in signals:
            signal.signal(sig, interrupt)
        try:
            hw = deepcopy(cfg['hardware'])
            hw['teensy']['serial_timeout_s'] = SENSOR_TIMEOUT_S
            journal.log('start', slot=slot, primary=primary, angle_deg=angle, mode=mode, configs=cfg)
            with TeensyInterface(hw) as teensy:
                journal.log('teensy_protocol', replies=teensy.check_protocol(), port=teensy.port)
                rc = Basicmicro(motor.PORT, 38400, timeout=.01, retries=2)
                try:
                    if not rc.Open():
                        raise motor.Fault('Could not open RoboClaw')
                    run = run_class(rc, journal, teensy, cfg, orientation=angle,
                                    target=point['target_rpm'], duty_percent=point['duty_percent'],
                                    plan=plan, point=point, window=window)
                    manifest = run.execute(True)
                finally:
                    rc.close()
        except BaseException as exc:
            manifest.update(outcome='fault', fault_latched=True, final_idle_verified=False, reason=repr(exc))
            journal.log('outer_fault', reason=repr(exc))
        finally:
            try:
                records = run.combined if run else []
                manifest.update(slot=slot, primary=primary, operator_orientation_deg=angle, source_configs=cfg,
                                combined_attempts=len(records), combined_accepted=sum(r['accepted'] for r in records),
                                orientation_screen=run.orientation_screen if run else None, mode=mode, revision=revision)
                if kind == onset.KIND:
                    manifest['experiment_kind'] = kind
                journal.finish(manifest, run.rows if run else [])
                export_combined(records, run.rows if run else [], journal.root/'combined.csv')
                archive_staged_trial(tmp, dest)
            finally:
                for sig in signals:
                    signal.signal(sig, old[sig])
        stopped = (manifest.get('outcome') != 'complete' or manifest.get('fault_latched')
                   or not manifest.get('final_idle_verified'))
        if stopped:
            print(f"Pass stopped: {manifest.get('reason')}. Verify physical standstill at the independent switch. "
                  f"Raw record: {dest}", flush=True)
        else:
            print(f'Standstill verified. Raw archive: {dest}. Analyzing the recording.', flush=True)
        from acquisition.results import publish
        bundle, report = publish(dest/'capture', slot, primary, angle)
        write_record(dest/'window.json', report)
        sync_directory(dest)
        print(f'Model results: {bundle}', flush=True)
        print(json.dumps(report, indent=2))
        return 0 if report['usable_window'] and not stopped else 1
