#!/usr/bin/env python3
"""MicroG interactive positive-duty bench utility (Linux/WSL terminal).
Read-only by default. No controller settings are written. Independent stop required.
"""
import argparse
import csv
import math
import os
import select
import termios
import tty
from collections import deque
import sys
import time
from datetime import datetime
from pathlib import Path

# Reuse the reviewed V5 controller interface; keep this utility's limits explicit.
import motor_velocity_trial_v5 as v5

# Motion Studio owns persistent hardware configuration. No configuration
# readbacks or writes are performed by this utility.
MAX_DUTY = 100.0
MAX_SPEED = 175000  # 5250 RPM at configured CPR; user-qualified ceiling.
MAX_CURRENT = 1.77
MAX_NEGATIVE_CURRENT = 0.99
MIN_VOLTAGE, MAX_VOLTAGE = 21.7, 24.5
CPR = 2000
RELEASE_TIMEOUT = 3.0
COAST_TIMEOUT = 30.0
GAP = 0.25
POLL = 0.05
REFRESH = 0.1
DISPLAY_INTERVAL = 2.0


class DutyRangeError(ValueError):
    pass


def parse_command(line, limit):
    s = line.strip().lower()
    if s in ('q', 'quit', 'exit'):
        return 'quit'
    if s == 'stop':
        return 0.0
    try:
        duty = float(s)
    except ValueError:
        raise ValueError('Enter a duty percentage, 0, or q.') from None
    if not math.isfinite(duty) or not 0 <= duty <= limit:
        raise DutyRangeError(f'Duty must be between 0 and {limit:g}%.')
    return duty


class CommandReader:
    """Single-owner terminal input; no buffered stdin or competing threads."""
    def __init__(self, limit):
        self.limit = limit
        self.commands = deque()
        self.stop_requested = False
        self.quit_requested = False
        self.input_fault = None
        self.buffer = ''
        self.fd = sys.stdin.fileno()
        self.saved = None
        self.prompt_enabled = True

    def __enter__(self):
        self.saved = termios.tcgetattr(self.fd)
        tty.setcbreak(self.fd)
        self.redraw()
        return self

    def __exit__(self, *args):
        if self.saved is not None:
            termios.tcsetattr(self.fd, termios.TCSAFLUSH, self.saved)
        print('\r\x1b[2K', end='', flush=True)

    def redraw(self):
        if self.prompt_enabled:
            print('\r\x1b[2KDuty %: ' + self.buffer, end='', flush=True)

    def message(self, text):
        print('\r\x1b[2K' + text, flush=True)
        self.redraw()

    def submit(self, line):
        if not line.strip():
            return
        try:
            command = parse_command(line, self.limit)
        except DutyRangeError as exc:
            self.input_fault = f'{exc} Received {line!r}'
            self.stop_requested = self.quit_requested = True
            self.commands.clear()
            return
        except ValueError as exc:
            self.message(f'{exc} Received {line!r}')
            return
        if command == 'quit' or command == 0:
            self.stop_requested = True
            self.quit_requested |= command == 'quit'
            self.commands.clear()
        elif self.stop_requested or self.quit_requested:
            self.message('Stop pending; re-enter duty after stationary verification.')
        else:
            self.commands.append(command)

    def poll(self):
        # Bound work per control iteration; read bytes directly from the fd.
        for _ in range(4):
            if not select.select([self.fd], [], [], 0)[0]:
                break
            raw = os.read(self.fd, 256)
            if not raw:
                self.submit('q')
                break
            for byte in raw:
                if byte in (10, 13):
                    line, self.buffer = self.buffer, ''
                    self.message('Duty %: ' + line)
                    self.submit(line)
                elif byte in (8, 127):
                    self.buffer = self.buffer[:-1]
                elif byte == 21:  # Ctrl+U
                    self.buffer = ''
                elif byte == 4:  # Ctrl+D
                    self.submit('q')
                elif 32 <= byte <= 126:
                    if len(self.buffer) >= 64:
                        self.input_fault = 'Input line too long'
                        self.stop_requested = self.quit_requested = True
                        self.commands.clear()
                    else:
                        self.buffer += chr(byte)
            self.redraw()

    def take(self):
        self.poll()
        if self.quit_requested:
            return 'quit'
        if self.stop_requested:
            return 0.0
        return self.commands.popleft() if self.commands else None

    def rearm(self):
        self.commands.clear()
        self.buffer = ''
        termios.tcflush(self.fd, termios.TCIFLUSH)
        if not self.quit_requested:
            self.stop_requested = False
        self.prompt_enabled = True
        self.redraw()


def observe(c):
    started = time.monotonic()
    data = c.safety()
    speed = v5.signed32(c.read(c.r.ReadSpeedM1)[0])
    encoder = v5.signed32(c.read(c.r.ReadEncM1)[0])
    now = time.monotonic()
    return now, data, speed, encoder, now-started


def log_sample(writer, start, phase, duty, sample):
    now, d, speed, encoder, latency = sample
    writer.writerow([now-start, phase, duty, d['pwm'], speed, speed*60/CPR,
                     encoder, d['current'], d['voltage'], hex(d['status']), latency*1000])


def check(sample, *, stopping=False):
    _, data, speed, _, latency = sample
    if data['status'] & ~v5.IDLE_MASK:
        raise RuntimeError(f"Controller fault: 0x{data['status']:08X}")
    if not -MAX_NEGATIVE_CURRENT < data['current'] < MAX_CURRENT:
        raise RuntimeError(f"Live current threshold reached: {data['current']:+.2f} A")
    if not MIN_VOLTAGE <= data['voltage'] <= MAX_VOLTAGE:
        raise RuntimeError(f"Live voltage outside limits: {data['voltage']:.1f} V")
    if not stopping and abs(speed) > MAX_SPEED:
        raise RuntimeError('Speed ceiling exceeded')
    if latency > GAP:
        raise RuntimeError('Telemetry transaction gap exceeded 250 ms')


def display_sample(sample, duty, elapsed, phase, reader=None):
    _, d, speed, _, _ = sample
    text = f't = {elapsed:g}s | {phase} | Duty={duty:g}% | Speed={speed*60/CPR:.2f} RPM | I={d["current"]:+.2f} A | V={d["voltage"]:.1f} V'
    if reader is None:
        print(text, flush=True)
    else:
        reader.message(text)


def stop(c, writer, start, powered_at=None, next_display=None):
    """One release command, bounded observation, no further nonzero commands."""
    print('\nReleasing motor; keep clear until stationary.', flush=True)
    last_readback = None
    try:
        t = time.monotonic()
        c.duty(0)
        if time.monotonic()-t > GAP:
            print('WARNING: zero-duty transaction delayed; use independent disconnect if state is uncertain.', flush=True)
        deadline = time.monotonic()+RELEASE_TIMEOUT
        coast = False
        stable_since = None
        previous_encoder = None
        previous_time = None
        while time.monotonic() < deadline:
            sample = observe(c)
            now, d, speed, encoder, _ = sample
            log_sample(writer, start, 'COAST' if coast else 'RELEASE', 0, sample)
            last_readback = (d['pwm'], d['status'], speed*60/CPR)
            check(sample, stopping=True)
            if powered_at is not None and next_display is not None and now >= next_display:
                display_sample(sample, 0, next_display-powered_at, 'COAST' if coast else 'RELEASE')
                next_display = powered_at + (math.floor((now-powered_at)/DISPLAY_INTERVAL)+1)*DISPLAY_INTERVAL
            if previous_time is not None and now-previous_time > GAP:
                raise RuntimeError('Shutdown observation interrupted')
            if not coast and d['pwm'] == 0 and d['status'] == v5.IDLE_MASK:
                coast = True
                deadline = now+COAST_TIMEOUT
                print('Zero PWM and idle verified; observing coast.', flush=True)
            if coast:
                if d['pwm'] != 0 or d['status'] != v5.IDLE_MASK:
                    raise RuntimeError('Idle lost during coast')
                stationary = speed == 0 and encoder == previous_encoder and abs(d['current']) <= .05
                stable_since = (now if stable_since is None else stable_since) if stationary else None
                if stable_since is not None and now-stable_since >= .5:
                    print('Stationary verified.', flush=True)
                    return True
            previous_encoder, previous_time = encoder, now
            time.sleep(POLL)
        raise RuntimeError(f'{"Coast" if coast else "Release"} timeout; last readback (PWM, status, RPM)={last_readback}')
    except (Exception, KeyboardInterrupt) as exc:
        print(f'WARNING: shutdown unverified ({exc}). Use independent power disconnect; keep clear.', flush=True)
        return False


def run(c, limit):
    Path('data').mkdir(exist_ok=True)
    path = Path('data') / ('duty_check_'+datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'.csv')
    start = time.monotonic()
    duty = 0.0
    attempted = False
    ever_attempted = False
    fault = False
    verified = True
    with path.open('x', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['time_s','phase','duty_percent','pwm','counts_s','rpm','encoder','current_A','voltage_V','status','telemetry_ms'])
        print(f'Log: {path}\nEnter 0–{limit:g}% then Enter; 0 stops and returns to prompt; q or Ctrl+C exits. Out-of-range duty aborts and exits.\nExtended mode: runs until 0, q, Ctrl+C, or fault. Short mode: 0.5 s limit.', flush=True)
        reader = CommandReader(limit)
        reader.__enter__()
        next_refresh = 0.0
        next_display = None
        last = time.monotonic()
        powered_at = None
        try:
            while True:
                now = time.monotonic()
                if attempted and now-last > GAP:
                    raise RuntimeError('Control gap exceeded 250 ms')
                if limit <= 2 and powered_at is not None and now-powered_at >= .5:
                    print('\nPowered time limit reached.')
                    break
                sample = observe(c)
                check(sample)
                if attempted and sample[0]-last > GAP:
                    raise RuntimeError('Control gap exceeded 250 ms')
                last = sample[0]
                log_sample(writer, start, 'DRIVE' if attempted else 'READY', duty, sample)
                if limit <= 2 and attempted and last-powered_at >= .5:
                    break
                if not attempted and (sample[1]['pwm'] != 0 or sample[1]['status'] != v5.IDLE_MASK or sample[2] != 0 or abs(sample[1]['current']) > .05):
                    raise RuntimeError('Unexpected motion or output before arming; use independent disconnect')
                changed = False
                new = reader.take()
                if new == 'quit':
                    if reader.input_fault is not None:
                        raise RuntimeError(reader.input_fault)
                    print('\nQUIT COMMAND ACCEPTED', flush=True)
                    break
                if new == 0:
                    reader.prompt_enabled = False
                    reader.message('STOP COMMAND ACCEPTED')
                    if attempted:
                        verified = stop(c, writer, start, powered_at, next_display)
                        attempted = False
                        if not verified:
                            fault = True
                            break
                    duty = 0.0
                    powered_at = None
                    next_display = None
                    last = time.monotonic()
                    next_refresh = 0.0
                    f.flush()
                    reader.rearm()
                    continue
                if new is not None:
                    changed = True
                    duty = new
                # Recheck stop before issuing a nonzero command, including refreshes.
                reader.poll()
                if reader.stop_requested:
                    continue
                now = time.monotonic()
                if attempted and now-last > GAP:
                    raise RuntimeError('Control gap before refresh')
                if limit <= 2 and powered_at is not None and now-powered_at >= .5:
                    break
                if duty and (changed or now >= next_refresh):
                    if not attempted:
                        attempted = True
                        ever_attempted = True
                        powered_at = now
                        next_display = now + DISPLAY_INTERVAL
                    t = time.monotonic()
                    c.duty(round(duty*32767/100))
                    if time.monotonic()-t > GAP:
                        raise RuntimeError('Duty transaction exceeded 250 ms')
                    next_refresh = t+REFRESH
                    if changed:
                        reader.message(f"Command acknowledged by controller: {duty:g}%")
                if attempted and next_display is not None and sample[0] >= next_display:
                    display_sample(sample, duty, next_display-powered_at, 'DRIVE', reader)
                    next_display = powered_at + (math.floor((sample[0]-powered_at)/DISPLAY_INTERVAL)+1)*DISPLAY_INTERVAL
                    f.flush()
                time.sleep(POLL)
        except KeyboardInterrupt:
            print('\nOperator interrupted.')
        except Exception as exc:
            fault = True
            print(f'\nFAULT: {exc}; no further powered commands.', flush=True)
            print('Use independent disconnect if state is uncertain.', flush=True)
        finally:
            reader.prompt_enabled = False
            try:
                if attempted:
                    reader.stop_requested = True
                    verified = stop(c, writer, start, powered_at, next_display)
                if reader.input_fault is not None:
                    fault = True
                f.flush()
            finally:
                reader.__exit__(None, None, None)
    print(f'\nLog: {path} | Fault: {fault} | Shutdown: {"verified" if verified and ever_attempted else "unverified" if ever_attempted else "no drive commanded"}')
    return int(fault or not verified)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--port', default=v5.PORT)
    p.add_argument('--run', action='store_true')
    p.add_argument('--bench-qualified', action='store_true')
    p.add_argument('--extended-qualified', action='store_true')
    a = p.parse_args()
    if a.run and (not a.bench_qualified or not sys.stdin.isatty()):
        p.error('Powered use requires a local interactive terminal and --bench-qualified')
    limit = MAX_DUTY if a.extended_qualified else 2.0
    c = v5.Controller(a.port)
    try:
        sample = observe(c)
        check(sample)
        _, d, speed, _, _ = sample
        print(f'Initial state: Duty=0% | Speed={speed*60/CPR:.2f} RPM | I={d["current"]:+.2f} A | V={d["voltage"]:.1f} V | Status=0x{d["status"]:08X}')
        if d['pwm'] != 0 or d['status'] != v5.IDLE_MASK or speed != 0 or abs(d['current']) > .05:
            raise RuntimeError('Motor is not stationary and idle')
    except Exception as exc:
        print(f'PREFLIGHT FAILED: {exc}; no motor commands sent.')
        return 1
    print('PREFLIGHT PASSED (live state only; Motion Studio owns configuration).')
    print(f'Duty input: 0–{limit:g}% | live speed ceiling: {MAX_SPEED*60/CPR:.0f} RPM')
    print(f'Live cutoffs: +{MAX_CURRENT:.2f} A / -{MAX_NEGATIVE_CURRENT:.2f} A; {MIN_VOLTAGE:.1f}–{MAX_VOLTAGE:.1f} V')
    if not a.run:
        print('Read-only preflight. No motor commands sent.')
        return 0
    return run(c, limit)


if __name__ == '__main__':
    raise SystemExit(main())
