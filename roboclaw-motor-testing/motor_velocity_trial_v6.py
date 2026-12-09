#!/usr/bin/env python3
"""MicroG V6: interactive PWM, direct speed and rolling signed current.
Requires the revised V5 module and duty_check.py beside this file.
Default: read-only preflight. Replay and self-test never open hardware.
No controller configuration writes. Independent hardware stop required.
"""
import argparse
import csv
import math
import statistics
import sys
import time
from collections import deque
from datetime import datetime
from pathlib import Path

import motor_velocity_trial_v5 as v5


class RollingCurrent:
    """Trailing sample mean over fresh, signed samples only; reset on gaps/stages."""
    def __init__(self, window=1.0, max_gap=0.25):
        self.window, self.max_gap = window, max_gap
        self.reset()

    def reset(self):
        self.points = deque()

    def add(self, t, current):
        if not math.isfinite(t) or not math.isfinite(current):
            raise ValueError('Nonfinite current sample')
        if self.points and not 0 < t-self.points[-1][0] <= self.max_gap:
            self.reset()
        self.points.append((t, current))
        self.expire(t)

    def expire(self, t):
        while self.points and self.points[0][0] < t-self.window:
            self.points.popleft()
        if self.points and t-self.points[-1][0] > self.max_gap:
            self.reset()

    def stats(self, t):
        self.expire(t)
        a = [x[1] for x in self.points]
        if not a:
            return (None, None, 0, None, None, None, 0.0)
        return (statistics.mean(a), statistics.stdev(a) if len(a)>1 else None,
                len(a), 100*sum(x == 0 for x in a)/len(a), min(a), max(a),
                self.points[-1][0]-self.points[0][0])


EXTRA = ['stage_id','command_time_s','current_sample_time_s','current_fresh',
         'rolling_current_A','rolling_current_sd_A','rolling_current_n',
         'rolling_current_zero_pct','rolling_current_min_A','rolling_current_max_A',
         'rolling_current_span_s','current_age_s']
FIELDS = v5.FIELDS + EXTRA


def arguments():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--port', default=v5.PORT)
    p.add_argument('--run', action='store_true')
    p.add_argument('--bench-qualified', action='store_true')
    p.add_argument('--extended-qualified', action='store_true')
    p.add_argument('--max-duty', type=float, default=None)
    p.add_argument('--duration', type=float, default=None, help='Maximum continuous powered segment, including duty changes')
    p.add_argument('--current-window', type=float, default=1.0)
    p.add_argument('--current-interval', type=float, default=0.05, help='Electrical polling target in seconds')
    p.add_argument('--display-interval', type=float, default=0.5)
    p.add_argument('--cpr', type=int, default=2000)
    p.add_argument('--max-speed', type=int, default=133333)
    p.add_argument('--replay', type=Path)
    p.add_argument('--self-test', action='store_true')
    a = p.parse_args()
    ceiling, duration = (10,30) if a.extended_qualified else (2,0.5)
    a.max_duty = ceiling if a.max_duty is None else a.max_duty
    a.duration = duration if a.duration is None else a.duration
    for x, lo, hi, label in [(a.max_duty,0,ceiling,'max-duty'),(a.duration,0,duration,'duration'),
                              (a.current_window,0,10,'current-window'),(a.display_interval,0,10,'display-interval')]:
        if not math.isfinite(x) or not lo < x <= hi:
            p.error(f'{label} must be > {lo} and <= {hi}')
    if not .01 <= a.current_interval <= .05 or a.current_window < a.current_interval:
        p.error('Current interval must be 0.01–0.05 s and window at least that long')
    if a.cpr <= 0 or not 0 < a.max_speed <= 133333:
        p.error('Invalid CPR or speed ceiling')
    if sum([a.run, bool(a.replay), a.self_test]) > 1:
        p.error('Run, replay and self-test are exclusive')
    if a.run and (not a.bench_qualified or not sys.stdin.isatty()):
        p.error('Powered use requires bench qualification and interactive terminal')
    return a


def replay(path, window):
    roll = RollingCurrent(window)
    prev = None
    seen = None
    out = path.with_name(path.stem + f'_current_window_{window:g}s.csv')
    count = 0
    with path.open(newline='') as f, out.open('x', newline='') as g:
        reader = csv.DictReader(f)
        writer = csv.writer(g)
        writer.writerow(['time_s','phase','duty_percent','current_sample_time_s','current_A']+EXTRA[4:11])
        for r in reader:
            phase = r['phase']
            duty = r.get('commanded_duty_percent', r.get('duty_percent'))
            key = (phase,duty,r.get('stage_id'))
            t = float(r['time_s'])
            st = float(r.get('current_sample_time_s') or r.get('safety_sample_time_s') or t)
            if r.get('current_fresh', r.get('fresh_safety', '1')) == '0':
                continue
            if key != prev:
                roll.reset()
                prev = key
            # Reused V5 telemetry must not become additional observations.
            if st == seen:
                continue
            seen = st
            current = float(r['current_A'])
            roll.add(st,current)
            writer.writerow([t,phase,duty,st,current,*roll.stats(st)])
            count += 1
    print(f'Replayed {count} fresh samples; {out}')


def run(c,a,safety):
    # Import the existing single-owner, nonblocking interactive input reader.
    from duty_check import CommandReader
    roll = RollingCurrent(a.current_window)
    Path('data').mkdir(exist_ok=True)
    path = Path('data') / ('motor_velocity_v6_'+datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'.csv')
    start = time.monotonic()
    next_sample = next_safety = next_display = start
    phase = 'READY'
    duty = 0.0
    stage = 0
    command_time = None
    drive_start = release_start = coast_start = stable_since = None
    last = previous_encoder = previous_time = safety_time = current_time = None
    next_refresh = 0
    attempted = ever_attempted = fault = quit_after = False
    verified = True
    count = missed = 0
    pending_duty_latency = None
    with path.open('x',newline='') as f, CommandReader(a.max_duty) as reader:
        writer = csv.DictWriter(f,fieldnames=FIELDS)
        writer.writeheader()
        reader.message(f'Log: {path} | 0 stops; q exits; max powered segment {a.duration:g}s')
        def release():
            nonlocal phase,duty,release_start,stable_since,command_time,verified,pending_duty_latency
            phase = 'RELEASE'
            duty = 0.0
            release_start = command_time = time.monotonic()
            stable_since = None
            verified = False
            roll.reset()
            reader.stop_requested = True
            reader.commands.clear()
            t = time.monotonic()
            c.duty(0)
            pending_duty_latency = (time.monotonic()-t)*1000
            if pending_duty_latency > v5.MAX_CONTROL_GAP*1000:
                raise RuntimeError('Release command transaction delayed')
            reader.message('Release requested; keep clear until stationary.')
        try:
            while True:
                now = time.monotonic()
                if last is not None and now-last > v5.MAX_CONTROL_GAP:
                    raise RuntimeError('Control gap exceeded 250 ms')
                if phase == 'DRIVE' and now-drive_start >= a.duration:
                    release()
                if phase == 'RELEASE' and now-release_start > v5.RELEASE_TIMEOUT:
                    raise RuntimeError('Release timeout: idle not verified')
                if phase == 'COAST' and now-coast_start > v5.COAST_TIMEOUT:
                    raise RuntimeError('Coast timeout')
                delay = next_sample-now
                if delay > 0:
                    time.sleep(delay)
                t0 = time.monotonic()
                enc = v5.signed32(c.read(c.r.ReadEncM1)[0])
                t1 = time.monotonic()
                ts = (t0+t1)/2
                sp0 = time.monotonic()
                speed = v5.signed32(c.read(c.r.ReadSpeedM1)[0])
                sp1 = time.monotonic()
                fresh = sp1 >= next_safety or phase == 'RELEASE' or safety_time is None
                sl = None
                if fresh:
                    s0 = time.monotonic()
                    pwm = c.read(c.r.ReadPWMs)[0]
                    i0 = time.monotonic()
                    current = c.read(c.r.ReadCurrents)[0]/100
                    i1 = time.monotonic()
                    current_time = (i0+i1)/2
                    voltage = c.read(c.r.ReadMainBatteryVoltage)[0]/10
                    status = c.read(c.r.ReadError)[0]
                    safety = dict(pwm=pwm,current=current,voltage=voltage,status=status)
                    safety_time = time.monotonic()
                    sl = (safety_time-s0)*1000
                    next_safety = s0+a.current_interval
                    roll.add(current_time,current)
                now = time.monotonic()
                dt = None if previous_time is None else ts-previous_time
                delta = None if previous_encoder is None else v5.signed32(enc-previous_encoder)
                stats = roll.stats(now)
                row = dict(sample=count,time_s=ts-start,phase=phase,actual_dt_s=dt,encoder_count=enc,delta_count=delta,
                           reported_counts_s=speed,reported_rpm=speed*60/a.cpr,speed_sample_time_s=(sp0+sp1)/2-start,
                           commanded_duty_percent=duty,reported_pwm=safety['pwm'],current_A=safety['current'],
                           voltage_V=safety['voltage'],status=hex(safety['status']),safety_sample_time_s=safety_time-start,
                           fresh_safety=int(fresh),encoder_latency_ms=(t1-t0)*1000,speed_latency_ms=(sp1-sp0)*1000,
                           safety_latency_ms=sl,duty_latency_ms=pending_duty_latency,sample_lateness_ms=max(0,(t0-next_sample)*1000),gap_detected=int(dt is not None and dt>.05),
                           stage_id=stage,command_time_s=None if command_time is None else command_time-start,
                           current_sample_time_s=current_time-start,current_fresh=int(fresh),current_age_s=now-current_time)
                row.update(zip(EXTRA[4:11],stats))
                writer.writerow(row)
                pending_duty_latency = None
                count += 1
                # Protection uses raw feedback only, not the rolling average.
                v5.check_safety(safety)
                if abs(speed)>a.max_speed or now-current_time>v5.MAX_CONTROL_GAP or now-t0>v5.MAX_CONTROL_GAP:
                    raise RuntimeError('Speed or telemetry freshness limit exceeded')
                if dt is not None and dt>v5.MAX_CONTROL_GAP:
                    raise RuntimeError('Encoder acquisition gap exceeded')
                last = now
                if phase == 'READY' and (safety['pwm'] or safety['status']!=v5.IDLE_MASK or speed or abs(safety['current'])>.05):
                    raise RuntimeError('Unexpected output while ready')
                if phase == 'RELEASE' and fresh and safety['pwm']==0 and safety['status']==v5.IDLE_MASK:
                    phase='COAST'; coast_start=now; roll.reset()
                    reader.message('Zero PWM and idle verified; observing coast.')
                elif phase == 'COAST':
                    if safety['pwm'] or safety['status']!=v5.IDLE_MASK:
                        raise RuntimeError('Idle lost during coast')
                    stationary = speed==0 and delta==0 and abs(safety['current'])<=.05 and (dt is not None and dt<=.05)
                    stable_since = (stable_since if stable_since is not None else now) if stationary else None
                    if fresh and stable_since is not None and now-stable_since>=.5:
                        verified=True; attempted=False; phase='READY'; roll.reset(); f.flush()
                        reader.message('Stationary verified.')
                        if quit_after or reader.quit_requested:
                            break
                        reader.rearm()
                new = reader.take()
                if reader.input_fault:
                    raise RuntimeError(reader.input_fault)
                if new == 'quit':
                    quit_after=True
                    if phase=='READY': break
                    if phase=='DRIVE': release()
                elif new == 0:
                    if phase=='DRIVE': release()
                    elif phase=='READY': reader.rearm()
                elif new is not None and phase in ('READY','DRIVE'):
                    reader.poll()
                    if not reader.stop_requested:
                        if time.monotonic()-last>v5.MAX_CONTROL_GAP:
                            raise RuntimeError('Control gap before command')
                        if phase=='READY':
                            drive_start=time.monotonic()
                        if time.monotonic()-drive_start>=a.duration:
                            release()
                        else:
                            stage+=1; duty=new; phase='DRIVE'; roll.reset()
                            attempted=ever_attempted=True; verified=False
                            command_time=time.monotonic()
                            c.duty(round(duty*32767/100))
                            pending_duty_latency=(time.monotonic()-command_time)*1000
                            if pending_duty_latency>v5.MAX_CONTROL_GAP*1000: raise RuntimeError('Duty transaction delayed')
                            next_refresh=command_time+v5.REFRESH_INTERVAL
                            reader.message(f'Command acknowledged: {duty:g}% | stage {stage}')
                if phase=='DRIVE':
                    reader.poll()
                    if not reader.stop_requested:
                        now=time.monotonic()
                        if now-drive_start>=a.duration:
                            release()
                        elif now>=next_refresh:
                            if now-last>v5.MAX_CONTROL_GAP: raise RuntimeError('Control gap before refresh')
                            c.duty(round(duty*32767/100))
                            pending_duty_latency=(time.monotonic()-now)*1000
                            if pending_duty_latency>v5.MAX_CONTROL_GAP*1000: raise RuntimeError('Duty refresh delayed')
                            next_refresh=now+v5.REFRESH_INTERVAL
                if now>=next_display:
                    avg='N/A' if stats[0] is None else f'{stats[0]:+.3f}'
                    reader.message(f'{ts-start:.2f}s | {row["phase"]} | Duty={row["commanded_duty_percent"]:g}% | RPM={row["reported_rpm"]:.2f} | I={safety["current"]:+.2f} A | Iavg={avg} A | n={stats[2]} | V={safety["voltage"]:.1f}')
                    next_display=now+a.display_interval; f.flush()
                previous_encoder,previous_time=enc,ts
                next_sample+=v5.SAMPLE_INTERVAL
                now=time.monotonic()
                if next_sample<now:
                    n=math.floor((now-next_sample)/v5.SAMPLE_INTERVAL)+1
                    missed+=n; next_sample+=n*v5.SAMPLE_INTERVAL
        except KeyboardInterrupt:
            print('\nOperator interrupted.')
        except Exception as exc:
            fault=True; print(f'\nFAULT: {exc}; no further nonzero commands.')
        finally:
            if attempted:
                # Reuse existing bounded V5 fallback, not an extended release timeout.
                print('Use independent disconnect if state is uncertain.')
                verified=v5.final_stop(c)
                if not verified: fault=True
            f.flush()
    print(f'Log: {path} | Samples={count} | Missed deadlines={missed} | Fault={fault} | Shutdown={"verified" if verified and ever_attempted else "unverified" if ever_attempted else "no drive commanded"}')
    c.timing_summary()
    return int(fault or not verified)


def self_test():
    r=RollingCurrent(1)
    for j,x in enumerate([0,.2,0,0,.1]): r.add(j*.1,x)
    assert abs(r.stats(.4)[0]-.06)<1e-12 and r.stats(.4)[3]==60
    r.add(.5,-.2); assert r.stats(.5)[0]<.06
    r.add(1.0,.3); assert r.stats(1)[2]==1  # gap reset
    r.reset(); assert r.stats(1)[2]==0
    r.add(1,0); r.add(1,.1); assert r.stats(1)[2]==1 # duplicate timestamp reset
    assert r.stats(1.3)[2]==0 # stale
    print('Rolling-current self-test passed (zeros, signed values, gap, duplicate, reset, stale).')


def main():
    a=arguments()
    if a.self_test: self_test(); return 0
    if a.replay: replay(a.replay,a.current_window); return 0
    # Reuse revised V5's readback reconciliation and protective preflight.
    a.duty=a.max_duty; a.rolling_window=a.current_window; a.settle=0
    c=v5.Controller(a.port)
    safety=v5.preflight(c,a)
    print(f'V6: 100 Hz target | electrical interval {a.current_interval:g}s | current window {a.current_window:g}s')
    print('Direct controller speed only; V5 calculated/rolling RPM columns intentionally blank.')
    if not a.run:
        print('Read-only preflight. No motor commands sent.'); return 0
    return run(c,a,safety)


if __name__=='__main__':
    raise SystemExit(main())
