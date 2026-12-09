#!/usr/bin/env python3
"""MicroG V5: Raspberry Pi 4 / Ubuntu, single-stage PWM trial.

Revision 2026-12-08: configuration reconciled with repeated readbacks.
Powered trials require configuration and bench qualification; no settings are written.
Preflight by default. --analyze reads an existing V4/V5 CSV without hardware.
"""
import argparse
import csv
import math
import statistics
import time
from collections import defaultdict, deque
from datetime import datetime
from pathlib import Path

PORT = '/dev/serial/by-id/usb-Basicmicro_Inc._USB_Roboclaw_2x7A-if00'
ADDRESS, BAUD = 128, 38400
SAMPLE_INTERVAL, DISPLAY_INTERVAL = 0.01, 0.5
REFRESH_INTERVAL, SAFETY_INTERVAL = 0.1, 0.05
# Requested nominal limits versus verified hardware readbacks (centiamps).
TARGET_MOTOR_CURRENT = 1.78
TARGET_REGEN_CURRENT = 2.00
EXPECTED_CURRENT_LIMITS = (178, 199)
EXPECTED_VOLTAGE_LIMITS = (206, 244, 0)
# Never allow the software cutoff to exceed the verified hardware limit.
MAX_CURRENT = min(TARGET_MOTOR_CURRENT, EXPECTED_CURRENT_LIMITS[0] / 100)
MAX_REGEN = min(TARGET_REGEN_CURRENT, EXPECTED_CURRENT_LIMITS[1] / 100)
# Existing conservative negative-current cutoff remains until the expanded
# operating envelope is independently qualified.
UNQUALIFIED_REGEN_CUTOFF = 0.99
ACTIVE_REGEN_CUTOFF = UNQUALIFIED_REGEN_CUTOFF
MAX_CONTROL_GAP = 0.25
MIN_VOLTAGE, MAX_VOLTAGE = 21.7, 24.5
RELEASE_TIMEOUT, COAST_TIMEOUT = 1.0, 10.0
IDLE_MASK, M1_IDLE = 0x03000000, 0x01000000


def signed32(value):
    return ((int(value) + 2**31) % 2**32) - 2**31


class RollingVelocity:
    """Timestamp-based trailing window; interpolate its left boundary.
    Unwrap encoder position and invalidate windows across long data gaps.
    """
    def __init__(self, window, cpr, max_gap):
        self.window, self.cpr, self.max_gap = window, cpr, max_gap
        self.points = deque()
        self.previous = None
        self.position = 0

    def update(self, timestamp, count):
        if self.previous is not None:
            old_t, old_count = self.previous
            self.position += signed32(count - old_count)
            if not 0 < timestamp - old_t <= self.max_gap:
                self.points.clear()
        self.previous = timestamp, count
        self.points.append((timestamp, self.position))
        left = timestamp - self.window
        while len(self.points) >= 2 and self.points[1][0] <= left:
            self.points.popleft()
        if len(self.points) < 2 or self.points[0][0] > left:
            return None
        t0, p0 = self.points[0]
        t1, p1 = self.points[1]
        left_position = p0 + (p1 - p0) * (left - t0) / (t1 - t0)
        return (self.position - left_position) * 60 / (self.cpr * self.window)


def describe(values):
    if not values:
        return 'N/A (no eligible samples)'
    ordered = sorted(values)
    p95 = ordered[math.ceil(0.95 * len(ordered)) - 1]
    sd = statistics.stdev(values) if len(values) > 1 else 0.0
    return (f'n={len(values)} | mean={statistics.mean(values):.3f} | '
            f'SD={sd:.3f} | median={statistics.median(values):.3f} | '
            f'p95={p95:.3f} | min={ordered[0]:.3f} | max={ordered[-1]:.3f}')


def numeric(row, name):
    value = row.get(name)
    if value is None or value == '':
        return None
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (ValueError, TypeError):
        return None


def analyze_csv(path, args):
    """Same measurement analysis for existing CSVs and new live trials."""
    with open(path, newline='') as stream:
        rows = list(csv.DictReader(stream))
    roller = RollingVelocity(args.rolling_window, args.cpr, args.max_gap)
    times, intervals, rolling, instant, reported = [], [], [], [], []
    currents, voltages, errors = [], [], []
    seen_safety = set()
    first = last = prev = None
    displacement = 0
    eligible_time = 0.0
    count = 0
    for row in rows:
        t = numeric(row, 'time_s')
        enc = numeric(row, 'encoder_count')
        if t is None or enc is None:
            continue
        if times and t > times[-1]:
            intervals.append((t - times[-1]) * 1000)
        times.append(t)
        rpm = roller.update(t, int(enc))
        if row.get('phase') != 'DRIVE' or not args.settle <= t < args.duration:
            prev = None
            continue
        count += 1
        if first is None:
            first = t
        last = t
        raw = numeric(row, 'calculated_rpm')
        read = numeric(row, 'reported_rpm')
        row_dt = numeric(row, 'actual_dt_s')
        if raw is not None and row_dt is not None and 0 < row_dt <= args.max_gap:
            instant.append(raw)
        if read is not None:
            reported.append(read)
        # Require the entire rolling window to lie in the plateau.
        if rpm is not None and t - args.rolling_window >= args.settle:
            rolling.append(rpm)
            if read is not None:
                errors.append(rpm - read)
        if prev is not None:
            old_t, old_enc = prev
            if 0 < t - old_t <= args.max_gap:
                displacement += signed32(int(enc) - old_enc)
                eligible_time += t - old_t
        prev = t, int(enc)
        # V4 records reused telemetry; the timestamp identifies unique reads.
        st = numeric(row, 'safety_sample_time_s')
        if st is not None and args.settle <= st < args.duration and st not in seen_safety:
            seen_safety.add(st)
            current, voltage = numeric(row, 'current_A'), numeric(row, 'voltage_V')
            if current is not None:
                currents.append(current)
            if voltage is not None:
                voltages.append(voltage)
    print('\nMEASUREMENT SUMMARY:', path)
    print(f'Plateau requested: [{args.settle:.3f}, {args.duration:.3f}) s, DRIVE only')
    print(f'Plateau rows: {count}; first={first}, last={last}')
    print('Instantaneous RPM (sample statistics):', describe(instant))
    print('Rolling RPM (sample statistics):', describe(rolling))
    print('Reported RPM (sample statistics):', describe(reported))
    print('Rolling minus reported RPM:', describe(errors))
    if errors:
        print(f'Rolling vs reported RMSE: {math.sqrt(statistics.mean(x*x for x in errors)):.3f} RPM')
    if eligible_time > 0:
        print(f'Displacement-based RPM (valid intervals): {displacement*60/(args.cpr*eligible_time):.3f}')
        print(f'Valid plateau interval coverage: {eligible_time:.3f} s')
    print('Signed current A (unique telemetry):', describe(currents))
    print('Bus voltage V (unique telemetry):', describe(voltages))
    print('Encoder sample intervals ms:', describe(intervals))
    if len(times) > 1 and times[-1] > times[0]:
        print(f'Effective encoder rate: {(len(times)-1)/(times[-1]-times[0]):.2f} Hz')
    print(f'Intervals exceeding {args.max_gap*1000:.1f} ms: '
          f'{sum(x > args.max_gap*1000 for x in intervals)}')
    if not count:
        print('No plateau statistics: settling period exceeds recorded DRIVE data.')
    elif last is not None and last < args.duration - args.max_gap:
        print('WARNING: plateau recording ends before requested powered duration.')
    print('Current remains uncalibrated; no friction torque inferred.')


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', default=PORT)
    parser.add_argument('--duty', type=float, default=10.0)
    parser.add_argument('--duration', type=float, default=30.0)
    parser.add_argument('--cpr', type=int, default=2000)
    parser.add_argument('--max-speed', type=int, default=133333)
    parser.add_argument('--rolling-window', type=float, default=0.1, help='Trailing window in seconds')
    parser.add_argument('--settle', type=float, default=20.0, help='Seconds from drive start before plateau statistics')
    parser.add_argument('--max-gap', type=float, default=0.05, help='Invalidate rolling estimate across larger gaps (seconds)')
    parser.add_argument('--analyze', nargs='+', type=Path, help='Offline analysis; does not open serial port')
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--bench-qualified', action='store_true', help='Confirm lab-approved current protection, independent stop, safe release and guarded bench setup have been verified')
    parser.add_argument('--regen-qualified', action='store_true', help='Confirm expanded regenerative operating envelope and independent current/clamp validation; does not modify controller settings')
    parser.add_argument('--extended-qualified', action='store_true', help='Confirm requested duty, duration and speed envelope qualified by staged testing')
    args = parser.parse_args()
    if not 0 < args.duty <= 10:
        parser.error('Duty must be between 0 and 10 percent (V4 envelope retained)')
    if not 0 < args.duration <= 30:
        parser.error('Duration must be between 0 and 30 seconds')
    if args.cpr <= 0 or not 0 < args.max_speed <= 133333:
        parser.error('CPR must be positive and speed limit must be 1–133333 counts/s')
    if not (math.isfinite(args.settle) and args.settle >= 0 and
            math.isfinite(args.rolling_window) and args.rolling_window >= SAMPLE_INTERVAL and
            math.isfinite(args.max_gap) and 0 < args.max_gap <= args.rolling_window):
        parser.error('Require finite settle >= 0 and 0 < max-gap <= rolling-window, window >= 0.01')
    if args.analyze and args.run:
        parser.error('--analyze and --run are mutually exclusive')
    if args.run and not args.bench_qualified:
        parser.error('Powered operation requires --bench-qualified')
    if args.run and (args.duty > 2 or args.duration > 0.5) and not args.extended_qualified:
        parser.error('Extended operating conditions require qualification')
    return args


class Controller:
    def __init__(self, port):
        from basicmicro import Basicmicro
        self.r = Basicmicro(port, BAUD)
        if not self.r.Open():
            raise RuntimeError('Could not connect to RoboClaw')
        self.latency = defaultdict(list)
        self.failures = defaultdict(int)
        print('Connected to RoboClaw')

    def transaction(self, method, *args):
        name = method.__name__
        start = time.monotonic()
        try:
            result = method(ADDRESS, *args)
            if not result or (isinstance(result, (tuple, list)) and not result[0]):
                raise RuntimeError(f'{name} failed')
            return result
        except Exception:
            self.failures[name] += 1
            raise
        finally:
            self.latency[name].append((time.monotonic() - start) * 1000)

    def read(self, method):
        return self.transaction(method)[1:]

    def duty(self, value):
        self.transaction(self.r.DutyM1, value)

    def safety(self):
        return {'pwm': self.read(self.r.ReadPWMs)[0],
                'current': self.read(self.r.ReadCurrents)[0] / 100,
                'voltage': self.read(self.r.ReadMainBatteryVoltage)[0] / 10,
                'status': self.read(self.r.ReadError)[0]}

    def timing_summary(self):
        print('\nSERIAL TRANSACTION LATENCY (ms; includes preflight and shutdown)')
        for name, values in sorted(self.latency.items()):
            print(f'{name}: {describe(values)} | failed calls={self.failures[name]}')


def check_safety(data):
    if data['status'] & ~IDLE_MASK:
        raise RuntimeError(f"Controller fault: 0x{data['status']:08X} | {data}")
    if data['current'] >= MAX_CURRENT:
        raise RuntimeError(f'Drive current threshold reached | {data}')
    if data['current'] <= -ACTIVE_REGEN_CUTOFF:
        raise RuntimeError(f'Negative current threshold reached | {data}')
    if not MIN_VOLTAGE <= data['voltage'] <= MAX_VOLTAGE:
        raise RuntimeError(f'Bus voltage outside limits | {data}')


def preflight(c, args):
    r = c.r
    firmware = c.read(r.ReadVersion)
    limits = c.read(r.ReadM1MaxCurrent)
    idle = c.read(r.GetPWMIdle)
    timeout = c.read(r.GetTimeout)
    voltage_limits = c.read(r.ReadMinMaxMainVoltages)
    encoder_modes = c.read(r.ReadEncoderModes)
    pin_functions = c.read(r.ReadPinFunctions)
    safety = c.safety()
    initial_speed = signed32(c.read(r.ReadSpeedM1)[0])
    for name, value in [('Firmware', firmware), ('Current limits', limits),
                        ('Idle configuration', idle), ('Communication timeout', timeout),
                        ('Voltage limits', voltage_limits), ('Encoder modes', encoder_modes),
                        ('Pin functions', pin_functions), ('Initial telemetry', safety),
                        ('Initial speed', initial_speed)]:
        print(f'{name}: {value}')
    global MAX_CURRENT, ACTIVE_REGEN_CUTOFF, MIN_VOLTAGE, MAX_VOLTAGE
    issues = []
    config_issues = []
    for name, actual, expected in [
        ('firmware', firmware[0].strip(), 'USB Roboclaw 2x7A v4.4.9'),
        ('M1 idle configuration', tuple(idle[:2]), (0.0, False)),
        ('communication timeout', tuple(timeout), (1.0,)),
        ('encoder modes', tuple(encoder_modes), (0, 0)),
        ('pin functions', tuple(pin_functions), (0, 0, 20, 0, 0)),
        ('idle status', safety['status'], IDLE_MASK),
        ('initial PWM', safety['pwm'], 0), ('initial speed', initial_speed, 0)]:
        if actual != expected:
            message = f'{name}: actual={actual!r}, expected={expected!r}'
            if name in ('idle status', 'initial PWM', 'initial speed'):
                issues.append(message)
            else:
                config_issues.append(message)
    # Motion Studio owns configuration; never increase software limits
    # beyond either the conservative baseline or actual hardware readbacks.
    if len(limits) < 2 or limits[0] <= 0 or limits[1] <= 0:
        config_issues.append('Invalid or zero hardware current limit')
    else:
        MAX_CURRENT = min(MAX_CURRENT, limits[0] / 100)
        ACTIVE_REGEN_CUTOFF = min(ACTIVE_REGEN_CUTOFF, limits[1] / 100)
    if len(voltage_limits) < 2 or not 0 < voltage_limits[0] < voltage_limits[1]:
        config_issues.append('Invalid hardware voltage limits')
    else:
        MIN_VOLTAGE = max(MIN_VOLTAGE, voltage_limits[0] / 10)
        MAX_VOLTAGE = min(MAX_VOLTAGE, voltage_limits[1] / 10)
        if MIN_VOLTAGE >= MAX_VOLTAGE:
            config_issues.append('No valid operating voltage window')
    for issue in config_issues:
        print('CONFIGURATION WARNING:', issue)
    if args.run:
        issues.extend(config_issues)
    if abs(safety['current']) > 0.05:
        issues.append('Unexpected initial current')
    try:
        check_safety(safety)
    except RuntimeError as exc:
        issues.append(str(exc))
    if issues:
        print('\nPREFLIGHT FAILED — no motor commands sent')
        for issue in issues:
            print(' -', issue)
        raise SystemExit(1)
    print(f'Requested current targets: motor={TARGET_MOTOR_CURRENT:.2f} A, regen={TARGET_REGEN_CURRENT:.2f} A')
    print(f'Active software cutoffs: +{MAX_CURRENT:.2f} A / -{ACTIVE_REGEN_CUTOFF:.2f} A')
    print(f'Active voltage window: {MIN_VOLTAGE:.1f}–{MAX_VOLTAGE:.1f} V')
    hardware_max = voltage_limits[1] / 10
    if safety['voltage'] > hardware_max:
        print(f'WARNING: measured bus {safety["voltage"]:.1f} V exceeds configured hardware maximum {hardware_max:.1f} V.')
        if args.run:
            raise SystemExit('POWERED PREFLIGHT BLOCKED: resolve bus voltage/configuration mismatch; no motor commands sent.')
        print('Read-only configuration check passed; powered preflight is not qualified.')
    else:
        print('\nREAD-ONLY PREFLIGHT PASSED; powered configuration not verified.' if config_issues else '\nPREFLIGHT PASSED')
    print(f'Duty: {args.duty}% | duration: {args.duration}s | CPR: {args.cpr}')
    print(f'Raw duty: {round(args.duty / 100 * 32767)} | speed ceiling: {args.max_speed} counts/s')
    print(f'Sample interval: {SAMPLE_INTERVAL}s | display interval: {DISPLAY_INTERVAL}s')
    print(f'Rolling window: {args.rolling_window}s | settling period: {args.settle}s')
    return safety


FIELDS = [
    'sample', 'time_s', 'phase', 'actual_dt_s', 'encoder_count', 'delta_count',
    'calculated_counts_s', 'calculated_rad_s', 'calculated_rpm',
    'reported_counts_s', 'reported_rpm', 'rpm_difference', 'speed_sample_time_s',
    'commanded_duty_percent', 'reported_pwm', 'current_A', 'voltage_V', 'status',
    'safety_sample_time_s',
    # New columns; preserve the original V4 schema as a prefix.
    'rolling_rpm', 'fresh_safety', 'encoder_latency_ms', 'speed_latency_ms',
    'safety_latency_ms', 'duty_latency_ms', 'sample_lateness_ms', 'gap_detected'
]


def final_stop(c):
    """V4 bounded stop observation; physical isolation remains independent."""
    verified, fault = False, False
    try:
        print('\nSending final zero-duty command')
        c.duty(0)
        deadline = time.monotonic() + RELEASE_TIMEOUT
        while time.monotonic() < deadline:
            final = c.safety()
            speed = signed32(c.read(c.r.ReadSpeedM1)[0])
            print(f"FINAL | PWM={final['pwm']} | I={final['current']:+.2f} A | "
                  f"Speed={speed} | V={final['voltage']:.1f} V | Status=0x{final['status']:08X}", flush=True)
            try:
                check_safety(final)
            except RuntimeError as exc:
                fault = True
                print(f'Stop observation fault: {exc}', flush=True)
                print('Use independent power disconnect; continuing bounded observation only.', flush=True)
            if final['pwm'] == 0 and abs(final['current']) <= 0.05 and speed == 0 and final['status'] == IDLE_MASK:
                verified = True
                break
            time.sleep(0.05)
    except (Exception, KeyboardInterrupt) as exc:
        fault = True
        print(f'Stop verification error: {exc}', flush=True)
    if verified:
        print('Final idle state verified.')
    else:
        print('WARNING: Safe stationary state not verified. Use independent power disconnect.', flush=True)
    return verified and not fault


def run_trial(c, args, safety):
    Path('data').mkdir(exist_ok=True)
    filename = Path('data') / ('motor_velocity_v5_' + datetime.now().strftime('%Y%m%d_%H%M%S_%f') + '.csv')
    duty_raw = round(args.duty / 100 * 32767)
    roller = RollingVelocity(args.rolling_window, args.cpr, args.max_gap)
    sample_count = drive_samples = missed_intervals = 0
    previous_encoder = previous_time = None
    phase = 'DRIVE'
    release_start = coast_start = stationary_since = None
    motion_attempted = completed = False
    start = time.monotonic()
    with open(filename, 'x', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(FIELDS)
        try:
            print('\nSTARTING POWERED EXPERIMENT')
            print(f'Data file: {filename}\n', flush=True)
            motion_attempted = True
            start = time.monotonic()
            c.duty(duty_raw)
            pending_duty_latency = c.latency['DutyM1'][-1]
            next_sample = next_display = next_safety = safety_time = start
            next_refresh = start + REFRESH_INTERVAL
            while True:
                now = time.monotonic()
                duty_latency = pending_duty_latency
                pending_duty_latency = None
                if phase == 'DRIVE':
                    if previous_time is not None and now - previous_time > MAX_CONTROL_GAP:
                        raise RuntimeError('Acquisition/control gap exceeded 250 ms; do not refresh drive')
                    if now - start >= args.duration:
                        phase = 'RELEASE'
                        release_start = time.monotonic()
                        print('\nRequesting zero duty', flush=True)
                        c.duty(0)
                        duty_latency = c.latency['DutyM1'][-1]
                    elif now >= next_refresh:
                        c.duty(duty_raw)
                        duty_latency = c.latency['DutyM1'][-1]
                        next_refresh = now + REFRESH_INTERVAL
                elif phase == 'RELEASE' and now - release_start > RELEASE_TIMEOUT:
                    raise RuntimeError('Release timeout: idle not verified')
                elif phase == 'COAST' and now - coast_start > COAST_TIMEOUT:
                    raise RuntimeError('Motor did not stop within coast timeout')

                delay = next_sample - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                t_before = time.monotonic()
                encoder = signed32(c.read(c.r.ReadEncM1)[0])
                t_after = time.monotonic()
                sample_time = (t_before + t_after) / 2
                speed_before = time.monotonic()
                reported_speed = signed32(c.read(c.r.ReadSpeedM1)[0])
                speed_after = time.monotonic()
                speed_sample_time = (speed_before + speed_after) / 2
                reported_rpm = reported_speed * 60 / args.cpr
                fresh_safety = time.monotonic() >= next_safety or phase == 'RELEASE'
                safety_latency = None
                if fresh_safety:
                    safety_before = time.monotonic()
                    safety = c.safety()
                    safety_time = time.monotonic()
                    safety_latency = (safety_time - safety_before) * 1000
                    next_safety = safety_time + SAFETY_INTERVAL
                elapsed = sample_time - start
                actual_dt = delta_count = calculated_speed = calculated_rad_s = calculated_rpm = rpm_difference = None
                if previous_encoder is not None:
                    actual_dt = sample_time - previous_time
                    delta_count = signed32(encoder - previous_encoder)
                    calculated_speed = delta_count / actual_dt
                    calculated_rad_s = calculated_speed * 2 * math.pi / args.cpr
                    calculated_rpm = calculated_speed * 60 / args.cpr
                    rpm_difference = calculated_rpm - reported_rpm
                rolling_rpm = roller.update(sample_time, encoder)
                gap = actual_dt is not None and actual_dt > args.max_gap
                if gap:
                    stationary_since = None
                commanded_duty = args.duty if phase == 'DRIVE' else 0
                writer.writerow([sample_count, elapsed, phase, actual_dt, encoder, delta_count,
                    calculated_speed, calculated_rad_s, calculated_rpm, reported_speed,
                    reported_rpm, rpm_difference, speed_sample_time - start, commanded_duty,
                    safety['pwm'], safety['current'], safety['voltage'], f"0x{safety['status']:08X}",
                    safety_time - start, rolling_rpm, int(fresh_safety),
                    (t_after - t_before)*1000, (speed_after - speed_before)*1000,
                    safety_latency, duty_latency, max(0.0, (t_before-next_sample)*1000), int(gap)])
                sample_count += 1
                if phase == 'DRIVE':
                    drive_samples += 1
                try:
                    check_safety(safety)
                    if phase == 'DRIVE' and actual_dt is not None and actual_dt > MAX_CONTROL_GAP:
                        raise RuntimeError('Acquisition/control gap exceeded 250 ms')
                    if phase == 'DRIVE' and time.monotonic() - sample_time > MAX_CONTROL_GAP:
                        raise RuntimeError('Telemetry transaction delay exceeded 250 ms')
                    if abs(reported_speed) > args.max_speed:
                        raise RuntimeError(f'Speed ceiling exceeded: {reported_speed} counts/s')
                except RuntimeError:
                    f.flush()
                    print(f'\nFAULT TELEMETRY | time={elapsed:.6f} | phase={phase} | '
                          f'encoder={encoder} | speed={reported_speed} | {safety}', flush=True)
                    raise
                if phase == 'RELEASE' and fresh_safety:
                    if safety['pwm'] == 0 and safety['status'] & M1_IDLE:
                        phase = 'COAST'
                        coast_start = time.monotonic()
                        print('\nZero PWM and M1 idle verified', flush=True)
                elif phase == 'COAST' and fresh_safety:
                    if safety['pwm'] != 0:
                        raise RuntimeError('PWM became active during coast')
                    if not safety['status'] & M1_IDLE:
                        raise RuntimeError('M1 idle status lost')
                if sample_time >= next_display:
                    calc = f'{calculated_rpm:8.2f}' if calculated_rpm is not None else '     N/A'
                    roll = f'{rolling_rpm:8.2f}' if rolling_rpm is not None else '     N/A'
                    dt = f'{actual_dt*1000:.2f}' if actual_dt is not None else 'N/A'
                    print(f'{elapsed:6.2f}s | {phase:7s} | Enc={encoder:10d} | '
                          f'Calc={calc} | Roll={roll} | Read={reported_rpm:8.2f} RPM | '
                          f"PWM={safety['pwm']:5d} | I={safety['current']:+.2f} A | "
                          f"V={safety['voltage']:.1f} V | dt={dt} ms", flush=True)
                    while next_display <= sample_time:
                        next_display += DISPLAY_INTERVAL
                    f.flush()
                if phase == 'COAST':
                    stationary = (reported_speed == 0 and delta_count == 0 and safety['pwm'] == 0
                                  and abs(safety['current']) <= 0.05 and safety['status'] == IDLE_MASK)
                    if stationary:
                        if stationary_since is None:
                            stationary_since = sample_time
                        elif sample_time - stationary_since >= 0.5:
                            completed = True
                            print('\nMotor stationary.')
                            break
                    else:
                        stationary_since = None
                previous_encoder, previous_time = encoder, sample_time
                next_sample += SAMPLE_INTERVAL
                now = time.monotonic()
                if next_sample < now:
                    missed = math.floor((now-next_sample)/SAMPLE_INTERVAL) + 1
                    missed_intervals += missed
                    next_sample += missed * SAMPLE_INTERVAL
        except KeyboardInterrupt:
            print('\nEXPERIMENT INTERRUPTED')
        except Exception as exc:
            print(f'\nEXPERIMENT ABORTED: {exc}', flush=True)
        finally:
            if motion_attempted:
                stop_ok = final_stop(c)
                completed = completed and stop_ok
            f.flush()
    print('\nEXPERIMENT SUMMARY')
    print(f'Completed normally: {completed}')
    print(f'Requested duty: {args.duty}% | requested powered duration: {args.duration}s')
    print(f'Total elapsed time: {time.monotonic()-start:.3f}s')
    print(f'Total samples: {sample_count} | powered samples: {drive_samples}')
    print(f'Missed intervals: {missed_intervals}')
    print(f'Data saved to: {filename}')
    c.timing_summary()
    # Post-processing only after the bounded shutdown observation finishes.
    analyze_csv(filename, args)
    return 0 if completed else 1


def main():
    global ACTIVE_REGEN_CUTOFF
    args = parse_args()
    ACTIVE_REGEN_CUTOFF = MAX_REGEN if args.regen_qualified else UNQUALIFIED_REGEN_CUTOFF
    if args.analyze:
        for path in args.analyze:
            analyze_csv(path, args)
        return 0
    c = Controller(args.port)
    safety = preflight(c, args)
    if not args.run:
        print('\nPreflight only. Motor not energized.')
        return 0
    return run_trial(c, args, safety)


if __name__ == '__main__':
    raise SystemExit(main())