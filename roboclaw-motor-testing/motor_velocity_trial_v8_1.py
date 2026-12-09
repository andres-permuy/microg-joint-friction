#!/usr/bin/env python3
"""MicroG V8.1: RPM-target experiments with empirical feedforward and bounded trim.
Requires the revised V5 module and duty_check.py beside this file.
Default: read-only preflight. Replay and self-test never open hardware.
No controller configuration writes. Independent hardware stop required.
"""
import argparse
import csv
import math
import json
import statistics
import sys
import time
from collections import deque
from datetime import datetime
from pathlib import Path

import motor_velocity_trial_v5 as v5


# Final-second means from duty_check_20261208_185632_012487.csv.
# Calibration is not a safety qualification or a torque calibration.
CALIBRATION = ((5,222.8447368421),(10,488.9447368421),(20,998.0368421053),
               (35,1766.0257894737),(45,2276.3684210526),(65,3299.3731578947),
               (75,3802.0436842105),(85,4291.6010526316))

def rpm_to_duty(rpm):
    if not math.isfinite(rpm) or not CALIBRATION[0][1] <= rpm <= CALIBRATION[-1][1]:
        raise ValueError('RPM outside measured calibration range; no extrapolation')
    for (d0,r0),(d1,r1) in zip(CALIBRATION,CALIBRATION[1:]):
        if r0 <= rpm <= r1:
            return d0+(rpm-r0)*(d1-d0)/(r1-r0)
    raise ValueError('No calibration bracket')

def target_band(a, target):
    return max(a.target_abs_rpm, target*a.target_rel_pct/100)

def initial_duty(a, target):
    estimate=rpm_to_duty(target)
    # Allow a capped initial command only if the target band overlaps the
    # predicted qualified envelope. Never increase the existing duty ceiling.
    if a.max_duty < CALIBRATION[0][0]:
        raise ValueError('Duty ceiling below measured calibration range')
    if target* a.cpr/60 >= a.max_speed:
        raise ValueError('Target reaches speed protection ceiling')
    if estimate>a.max_duty:
        lower=target-target_band(a,target)
        if lower<CALIBRATION[0][1] or rpm_to_duty(lower)>a.max_duty:
            raise ValueError('Target outside qualified duty envelope')
    return min(estimate,a.max_duty)

def trim_duty(a, target, mean_rpm, duty):
    error=target-mean_rpm
    if abs(error)<=target_band(a,target): return duty
    # Conservative proportional trim, at most 0.25 duty percentage points per
    # evaluation. Never reverse direction or exceed the qualified duty ceiling.
    change=max(-.25,min(.25,error/50*.25))
    return max(.01,min(a.max_duty,duty+change))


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


def advance_deadline(deadline, interval, observed):
    """Advance on the original time grid; never burst to catch up."""
    slots = max(1, math.floor((observed-deadline)/interval)+1)
    return deadline+slots*interval, slots-1


def diagnostics(roll, t):
    roll.expire(t)
    values = [x[1] for x in roll.points]
    if not values:
        return (None, None, None)
    n = len(values)
    return (math.sqrt(sum(x*x for x in values)/n),
            100*sum(x>0 for x in values)/n, 100*sum(x<0 for x in values)/n)


EXTRA = ['stage_id','command_time_s','current_sample_time_s','current_fresh',
         'rolling_current_A','rolling_current_sd_A','rolling_current_n',
         'rolling_current_zero_pct','rolling_current_min_A','rolling_current_max_A',
         'rolling_current_span_s','current_age_s']
LONG = ['long_current_A','long_current_sd_A','long_current_n','long_current_zero_pct',
        'long_current_min_A','long_current_max_A','long_current_span_s']
DIAG = ['rolling_reported_current_rms_A','rolling_current_positive_pct','rolling_current_negative_pct',
        'long_reported_current_rms_A','long_current_positive_pct','long_current_negative_pct',
        'electrical_missed_deadlines']
FIELDS = v5.FIELDS + EXTRA + LONG + DIAG + ['experiment_state','plateau_stable','speed_window_mean_rpm','speed_window_sd_rpm','speed_window_slope_rpm_s','target_rpm','target_error_rpm','feedforward_duty_percent','trim_count']

class Plateau:
    """Pure detector; time-based window, signed direct speed, fresh current only."""
    def __init__(self, a):
        self.a=a
        self.target=None
        self.reset()
    def reset(self):
        self.points=deque(); self.since=None; self.measure=None
        self.rpms=[]; self.currents=[]; self.last_current=None
        self.metrics=(None,None,None); self.state='SETTLE'; self.last=None
    def update(self,t,rpm,current=None,current_t=None):
        a=self.a
        if not math.isfinite(t) or not math.isfinite(rpm): raise ValueError('Invalid speed feedback')
        if self.last is not None and not 0<t-self.last<=.05:
            self.reset()
        self.last=t
        self.points.append((t,rpm))
        while self.points and self.points[0][0]<t-a.speed_window: self.points.popleft()
        stable=False
        if len(self.points)>=3 and t-self.points[0][0]>=a.speed_window*.95 and len(self.points)>=a.speed_window*80:
            xs=[x[0]-t for x in self.points]; ys=[x[1] for x in self.points]
            xm=sum(xs)/len(xs); ym=sum(ys)/len(ys)
            sd=statistics.stdev(ys); den=sum((x-xm)**2 for x in xs)
            slope=sum((x-xm)*(y-ym) for x,y in zip(xs,ys))/den
            self.metrics=(ym,sd,slope)
            stable=ym>=a.min_rpm and min(ys)>0 and sd<=max(a.abs_sd,abs(ym)*a.rel_sd/100) and abs(slope)<=a.slope
        if self.target is not None:
            band=target_band(a,self.target)
            stable=stable and all(abs(r-self.target)<=band for _,r in self.points)
        if not stable:
            self.since=None; self.measure=None; self.rpms=[]; self.currents=[]; self.last_current=None; self.state='SETTLE'
            return False
        if self.since is None: self.since=t
        self.state='CONFIRM'
        if t-self.since<a.dwell: return False
        if self.measure is None: self.measure=t
        self.state='MEASURE'; self.rpms.append((t,rpm))
        if current is not None and current_t is not None and current_t>=self.measure:
            if self.last_current is not None and not 0<current_t-self.last_current<=max(.05,2.5*a.current_interval):
                self.reset(); return False
            self.last_current=current_t; self.currents.append((current_t,current))
        return t-self.measure>=a.hold and len(self.currents)>=.8*a.hold/a.current_interval and self.currents[-1][0]-self.currents[0][0]>=max(0,a.hold-2.5*a.current_interval)
    def summary(self):
        r=[x[1] for x in self.rpms]; i=[x[1] for x in self.currents]
        return dict(measure_start=self.measure,measure_end=self.last,speed_n=len(r),mean_rpm=statistics.mean(r) if r else None,
                    speed_sd=statistics.stdev(r) if len(r)>1 else None,window_slope=self.metrics[2],current_n=len(i),
                    mean_current_A=statistics.mean(i) if i else None,current_sd_A=statistics.stdev(i) if len(i)>1 else None,
                    reported_rms_A=math.sqrt(sum(x*x for x in i)/len(i)) if i else None,
                    zero_pct=100*sum(x==0 for x in i)/len(i) if i else None,
                    positive_pct=100*sum(x>0 for x in i)/len(i) if i else None,
                    negative_pct=100*sum(x<0 for x in i)/len(i) if i else None)



def arguments():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--port', default=v5.PORT)
    p.add_argument('--run', action='store_true')
    p.add_argument('--bench-qualified', action='store_true')
    p.add_argument('--extended-qualified', action='store_true')
    p.add_argument('--max-duty', type=float, default=None)
    p.add_argument('--duration', type=float, default=None, help='Maximum continuous powered segment, including duty changes')
    p.add_argument('--current-window', type=float, default=1.0)
    p.add_argument('--long-current-window', type=float, default=5.0)
    p.add_argument('--current-interval', type=float, default=0.05, help='Electrical polling target in seconds')
    p.add_argument('--display-interval', type=float, default=0.5)
    p.add_argument('--cpr', type=int, default=2000)
    p.add_argument('--max-speed', type=int, default=133333)
    p.add_argument('--replay', type=Path)
    p.add_argument('--self-test', action='store_true')
    p.add_argument('--mode', choices=['manual','steady','sweep','monitor'], default='manual')
    p.add_argument('--rpms', type=float, nargs='+', default=[])
    p.add_argument('--estimate-rpm', type=float, nargs='+', help='Offline calibration estimates; no hardware access')
    p.add_argument('--target-abs-rpm',type=float,default=15)
    p.add_argument('--target-rel-pct',type=float,default=1)
    p.add_argument('--no-trim',action='store_true',help='Feedforward only')
    p.add_argument('--speed-window',type=float,default=2)
    p.add_argument('--dwell',type=float,default=2)
    p.add_argument('--hold',type=float,default=10)
    p.add_argument('--slope',type=float,default=2)
    p.add_argument('--rel-sd',type=float,default=1)
    p.add_argument('--abs-sd',type=float,default=1)
    p.add_argument('--min-rpm',type=float,default=5)
    p.add_argument('--settle-timeout',type=float,default=18)
    p.add_argument('--orientation',default='unspecified')
    a = p.parse_args()
    ceiling, duration = (10,30) if a.extended_qualified else (2,0.5)
    a.max_duty = ceiling if a.max_duty is None else a.max_duty
    a.duration = duration if a.duration is None else a.duration
    for x, lo, hi, label in [(a.max_duty,0,ceiling,'max-duty'),(a.duration,0,duration,'duration'),
                              (a.current_window,0,10,'current-window'),(a.display_interval,0,10,'display-interval')]:
        if not math.isfinite(x) or not lo < x <= hi:
            p.error(f'{label} must be > {lo} and <= {hi}')
    if not a.current_window <= a.long_current_window <= 60:
        p.error('Long current window must be >= short window and <= 60 s')
    if not .01 <= a.current_interval <= .05 or a.current_window < a.current_interval:
        p.error('Current interval must be 0.01–0.05 s and window at least that long')
    if a.cpr <= 0 or not 0 < a.max_speed <= 133333:
        p.error('Invalid CPR or speed ceiling')
    if sum([a.run, bool(a.replay), a.self_test]) > 1:
        p.error('Run, replay and self-test are exclusive')
    if a.mode in ('steady','sweep'):
        if not a.extended_qualified: p.error('Automatic modes require extended qualification')
        if any(not math.isfinite(x) or x<=0 for x in (a.speed_window,a.dwell,a.hold,a.slope,a.rel_sd,a.abs_sd,a.min_rpm,a.settle_timeout)) or a.speed_window<.5 or a.hold<1:
            p.error('Invalid detector settings')
        if a.speed_window+a.dwell>=a.settle_timeout or a.settle_timeout+a.hold+.1>a.duration:
            p.error('Detector and hold must fit the powered segment limit')
    if not 0<a.target_abs_rpm<=25 or not 0<a.target_rel_pct<=2:
        p.error('Target tolerances must be positive and <=25 RPM / 2 percent')
    if a.estimate_rpm is not None and (a.run or a.replay or a.self_test):
        p.error('Estimation is offline only')
    if a.mode in ('steady','sweep'):
        if not (len(a.rpms)==1 if a.mode=='steady' else 2<=len(a.rpms)<=20):
            p.error('Steady requires one RPM; sweep requires 2–20 RPMs')
        for target in a.rpms:
            try: initial_duty(a,target)
            except ValueError as exc: p.error(f'{target:g} RPM: {exc}')
    elif a.rpms: p.error('--rpms is only for steady or sweep')
    if a.run and (not a.bench_qualified or not sys.stdin.isatty()):
        p.error('Powered use requires bench qualification and interactive terminal')
    return a


def replay(path, window, long_window):
    roll = RollingCurrent(window)
    long_roll = RollingCurrent(long_window)
    prev = None
    seen = None
    out = path.with_name(path.stem + f'_v6_1_current_{window:g}s_{long_window:g}s.csv')
    count = 0
    with path.open(newline='') as f, out.open('x', newline='') as g:
        reader = csv.DictReader(f)
        writer = csv.writer(g)
        writer.writerow(['time_s','phase','duty_percent','current_sample_time_s','current_A']+EXTRA[4:11]+LONG+DIAG[:-1])
        for r in reader:
            phase = r['phase']
            duty = r.get('commanded_duty_percent', r.get('duty_percent'))
            key = (phase,duty,r.get('stage_id'))
            t = float(r['time_s'])
            st = float(r.get('current_sample_time_s') or r.get('safety_sample_time_s') or t)
            if r.get('current_fresh', r.get('fresh_safety', '1')) == '0':
                continue
            if key != prev:
                roll.reset(); long_roll.reset()
                prev = key
            # Reused V5 telemetry must not become additional observations.
            if st == seen:
                continue
            seen = st
            current = float(r['current_A'])
            roll.add(st,current)
            long_roll.add(st,current)
            writer.writerow([t,phase,duty,st,current,*roll.stats(st),*long_roll.stats(st),*diagnostics(roll,st),*diagnostics(long_roll,st)])
            count += 1
    print(f'Replayed {count} fresh samples; {out}')


def run(c,a,safety):
    # Import the existing single-owner, nonblocking interactive input reader.
    from duty_check import CommandReader
    class Reader(CommandReader):
        cancelled=False
        def submit(self,line):
            if line.strip().lower()=='start' and a.mode in ('steady','sweep'):
                if not self.stop_requested and not self.quit_requested:
                    self.commands.append('start')
                return
            super().submit(line)
            if self.stop_requested or self.quit_requested: self.cancelled=True
    detector=Plateau(a)
    target=None; feedforward=None; trim_count=0; next_trim=0
    pending=deque(); summaries=[]; stage_result=None; auto_active=False; auto_ready_at=None
    roll = RollingCurrent(a.current_window)
    long_roll = RollingCurrent(a.long_current_window)
    electrical_missed = electrical_count = 0
    first_current = last_current = None
    Path('data').mkdir(exist_ok=True)
    path = Path('data') / ('motor_velocity_v8_1_'+datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'.csv')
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
    manifest=path.with_suffix('.json')
    manifest.write_text(json.dumps({'outcome':'in_progress','settings':vars(a),'current_kind':'uncalibrated controller telemetry'},default=str,indent=2))
    with path.open('x',newline='') as f, Reader(a.max_duty) as reader:
        writer = csv.DictWriter(f,fieldnames=FIELDS)
        writer.writeheader()
        reader.message(f'Log: {path} | mode={a.mode} | 0 stops/cancels; q exits; max powered segment {a.duration:g}s')
        if a.mode in ('steady','sweep'): reader.message(f'RPM plan {a.rpms}; type start to authorize; each stage stops before next.')
        def finish_stage(reason):
            nonlocal stage_result
            if a.mode in ('steady','sweep') and stage_result is None:
                stage_result=dict(stage_id=stage,target_rpm=target,feedforward_duty_percent=feedforward,duty_percent=duty,trim_count=trim_count,outcome=reason,shutdown_verified=False,**detector.summary())
                for k in ('measure_start','measure_end'):
                    if stage_result[k] is not None: stage_result[k]-=start
                summaries.append(stage_result)
        def cancel():
            nonlocal auto_active,auto_ready_at
            pending.clear(); auto_active=False; auto_ready_at=None

        def release():
            nonlocal phase,duty,release_start,stable_since,command_time,verified,pending_duty_latency
            phase = 'RELEASE'
            duty = 0.0
            release_start = command_time = time.monotonic()
            stable_since = None
            verified = False
            roll.reset(); long_roll.reset()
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
                    finish_stage('powered_timeout'); cancel(); release()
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
                # Tie electrical deadlines to the same monotonic grid as encoder acquisition.
                # Evaluate against the scheduled tick, not transaction completion jitter.
                scheduled_due = next_sample + 1e-9 >= next_safety
                fresh = scheduled_due or phase == 'RELEASE' or safety_time is None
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
                    if scheduled_due:
                        next_safety, skipped = advance_deadline(next_safety, a.current_interval, max(next_safety, next_sample + 1e-9, s0))
                        electrical_missed += skipped
                    roll.add(current_time,current)
                    long_roll.add(current_time,current)
                    electrical_count += 1
                    if first_current is None: first_current = current_time
                    last_current = current_time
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
                row.update(target_rpm=target,target_error_rpm=None if target is None else target-row['reported_rpm'],feedforward_duty_percent=feedforward,trim_count=trim_count)
                row.update(experiment_state=detector.state if phase=='DRIVE' and a.mode in ('steady','sweep') else phase,
                           plateau_stable=int(detector.state in ('CONFIRM','MEASURE') and phase=='DRIVE' and a.mode in ('steady','sweep')))
                if phase=='DRIVE' and a.mode in ('steady','sweep'):
                    row.update(zip(['speed_window_mean_rpm','speed_window_sd_rpm','speed_window_slope_rpm_s'],detector.metrics))
                row.update(zip(EXTRA[4:11],stats))
                long_stats = long_roll.stats(now)
                row.update(zip(LONG,long_stats))
                row.update(zip(DIAG,(*diagnostics(roll,now),*diagnostics(long_roll,now),electrical_missed)))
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
                    phase='COAST'; coast_start=now; roll.reset(); long_roll.reset()
                    reader.message('Zero PWM and idle verified; observing coast.')
                elif phase == 'COAST':
                    if safety['pwm'] or safety['status']!=v5.IDLE_MASK:
                        raise RuntimeError('Idle lost during coast')
                    stationary = speed==0 and delta==0 and abs(safety['current'])<=.05 and (dt is not None and dt<=.05)
                    stable_since = (stable_since if stable_since is not None else now) if stationary else None
                    if fresh and stable_since is not None and now-stable_since>=.5:
                        verified=True; attempted=False; phase='READY'; roll.reset(); long_roll.reset(); f.flush()
                        reader.message('Stationary verified.')
                        if stage_result is not None: stage_result['shutdown_verified']=True
                        reader.poll()
                        if reader.input_fault: raise RuntimeError(reader.input_fault)
                        if quit_after or reader.quit_requested:
                            break
                        if reader.cancelled: cancel()
                        if auto_active and pending: auto_ready_at=now+1.0
                        else: auto_active=False
                        # Do not flush operator input before an automatic restart.
                        reader.stop_requested=False; reader.commands.clear(); reader.cancelled=False
                        reader.redraw()
                new = reader.take()
                if reader.input_fault:
                    raise RuntimeError(reader.input_fault)
                if new == 'quit':
                    if phase=='DRIVE': finish_stage('operator_quit')
                    cancel(); quit_after=True
                    if phase=='READY': break
                    if phase=='DRIVE': release()
                elif new == 0:
                    if reader.cancelled:
                        if phase=='DRIVE': finish_stage('operator_stop')
                        cancel()
                    if phase=='DRIVE': release()
                    elif phase=='READY': reader.rearm()
                if new=='start':
                    if a.mode in ('steady','sweep') and phase=='READY' and not auto_active and not reader.stop_requested:
                        pending.extend(a.rpms); auto_active=True; auto_ready_at=now
                    new=None
                if a.mode=='monitor': new=None
                if a.mode in ('steady','sweep'):
                    new=None
                    if auto_active and pending and phase=='READY' and auto_ready_at is not None and now>=auto_ready_at and not reader.stop_requested and not reader.buffer:
                        target=pending.popleft(); feedforward=rpm_to_duty(target); new=initial_duty(a,target); auto_ready_at=None
                if a.mode=='steady' and phase=='DRIVE': new=None
                if isinstance(new,(float,int)) and new>0 and phase in ('READY','DRIVE'):
                    reader.poll()
                    if not reader.stop_requested:
                        if time.monotonic()-last>v5.MAX_CONTROL_GAP:
                            raise RuntimeError('Control gap before command')
                        if phase=='READY':
                            drive_start=time.monotonic()
                        if time.monotonic()-drive_start>=a.duration:
                            release()
                        else:
                            stage+=1; duty=new; phase='DRIVE'; roll.reset(); long_roll.reset(); detector.reset(); stage_result=None
                            detector.target=target; trim_count=0; next_trim=time.monotonic()+a.speed_window+1
                            attempted=ever_attempted=True; verified=False
                            command_time=time.monotonic()
                            c.duty(round(duty*32767/100))
                            pending_duty_latency=(time.monotonic()-command_time)*1000
                            if pending_duty_latency>v5.MAX_CONTROL_GAP*1000: raise RuntimeError('Duty transaction delayed')
                            next_refresh=command_time+v5.REFRESH_INTERVAL
                            reader.message(f'Command acknowledged: {duty:g}% | stage {stage} | target RPM={target}')
                if phase=='DRIVE' and a.mode in ('steady','sweep') and command_time<=ts and not reader.stop_requested:
                    if detector.update((sp0+sp1)/2,row['reported_rpm'],safety['current'] if fresh else None,current_time if fresh else None):
                        finish_stage('measured'); release()
                    elif now-drive_start>=a.settle_timeout and (detector.measure is None or detector.measure-drive_start>a.settle_timeout):
                        finish_stage('settle_timeout'); cancel(); release()
                    elif not a.no_trim and detector.state=='SETTLE' and now>=next_trim and detector.metrics[0] is not None and abs(detector.metrics[2])<=a.slope:
                        adjusted=trim_duty(a,target,detector.metrics[0],duty)
                        next_trim=now+a.speed_window+1
                        if abs(adjusted-duty)>1e-6:
                            reader.poll()
                            if not reader.stop_requested:
                                if time.monotonic()-drive_start>=a.duration or time.monotonic()-last>v5.MAX_CONTROL_GAP:
                                    raise RuntimeError('Timing limit before trim')
                                command_time=time.monotonic()
                                c.duty(round(adjusted*32767/100))
                                pending_duty_latency=(time.monotonic()-command_time)*1000
                                if pending_duty_latency>v5.MAX_CONTROL_GAP*1000: raise RuntimeError('Trim transaction delayed')
                                duty=adjusted; trim_count+=1; next_refresh=command_time+v5.REFRESH_INTERVAL
                                detector.reset(); roll.reset(); long_roll.reset()
                                reader.message(f'RPM trim: {duty:.3f}% | target {target:g} RPM')
                if phase=='DRIVE':
                    reader.poll()
                    if not reader.stop_requested:
                        now=time.monotonic()
                        if now-drive_start>=a.duration:
                            finish_stage('powered_timeout'); cancel(); release()
                        elif now>=next_refresh:
                            if now-last>v5.MAX_CONTROL_GAP: raise RuntimeError('Control gap before refresh')
                            c.duty(round(duty*32767/100))
                            pending_duty_latency=(time.monotonic()-now)*1000
                            if pending_duty_latency>v5.MAX_CONTROL_GAP*1000: raise RuntimeError('Duty refresh delayed')
                            next_refresh=now+v5.REFRESH_INTERVAL
                if now>=next_display:
                    avg='N/A' if stats[0] is None else f'{stats[0]:+.3f}'
                    long_avg='N/A' if long_stats[0] is None else f'{long_stats[0]:+.3f}'
                    reader.message(f'{ts-start:.2f}s | {row["experiment_state"]} | Duty={row["commanded_duty_percent"]:g}% | RPM={row["reported_rpm"]:.2f} | I={safety["current"]:+.2f} A | Iavg={avg} A | Ilong={long_avg} A | n={stats[2]} | V={safety["voltage"]:.1f}')
                    next_display=now+a.display_interval; f.flush()
                previous_encoder,previous_time=enc,ts
                next_sample+=v5.SAMPLE_INTERVAL
                now=time.monotonic()
                if next_sample<now:
                    n=math.floor((now-next_sample)/v5.SAMPLE_INTERVAL)+1
                    missed+=n; next_sample+=n*v5.SAMPLE_INTERVAL
        except KeyboardInterrupt:
            print('\nOperator interrupted.'); cancel()
            if phase=='DRIVE': finish_stage('operator_interrupt')
        except Exception as exc:
            fault=True; cancel(); print(f'\nFAULT: {exc}; no further nonzero commands.')
            if phase=='DRIVE': finish_stage('fault')
        finally:
            if attempted:
                # Reuse existing bounded V5 fallback, not an extended release timeout.
                print('Use independent disconnect if state is uncertain.')
                verified=v5.final_stop(c)
                if stage_result is not None: stage_result['shutdown_verified']=verified
                if not verified: fault=True
            f.flush()
    summary_path=path.with_name(path.stem+'_plateaus.csv')
    if summaries:
        with summary_path.open('x',newline='') as g:
            w=csv.DictWriter(g,fieldnames=list(summaries[0])); w.writeheader(); w.writerows(summaries)
        print(f'Plateau summaries: {summary_path}')
    tmp=manifest.with_suffix('.tmp')
    tmp.write_text(json.dumps({'outcome':'fault' if fault else 'session_ended','shutdown_verified':verified if ever_attempted else None,'settings':vars(a),'current_kind':'uncalibrated controller telemetry','plateaus':summaries},default=str,indent=2)); tmp.replace(manifest)
    print(f'Log: {path} | Samples={count} | Missed deadlines={missed} | Fault={fault} | Shutdown={"verified" if verified and ever_attempted else "unverified" if ever_attempted else "no drive commanded"}')
    rate = (electrical_count-1)/(last_current-first_current) if electrical_count>1 and last_current>first_current else 0.0
    print(f'Electrical reads={electrical_count} | effective polling rate={rate:.2f} Hz | skipped electrical deadlines={electrical_missed}')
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
    assert diagnostics(r,1.3)==(None,None,None)
    r.add(2,0); r.add(2.1,-.2); r.add(2.2,.2)
    rms,pos,neg=diagnostics(r,2.2)
    assert abs(rms-math.sqrt(.08/3))<1e-12 and abs(pos-100/3)<1e-12 and pos==neg
    deadline=0.0
    for j in range(100):
        deadline,skipped=advance_deadline(deadline,.01,j*.01+.002)
        assert skipped==0 and abs(deadline-(j+1)*.01)<1e-10
    d,k=advance_deadline(0,.01,.035); assert abs(d-.04)<1e-12 and k==3
    from types import SimpleNamespace
    a=SimpleNamespace(speed_window=1,dwell=.5,hold=1,min_rpm=5,abs_sd=1,rel_sd=1,slope=2,current_interval=.01)
    d=Plateau(a)
    assert not any(d.update(j/100,0,0,j/100) for j in range(400))
    d.reset(); assert not any(d.update(j/100,20+j/10,0,j/100) for j in range(400))
    d.reset(); assert any(d.update(j/100,100,-.1,j/100) for j in range(400))
    assert abs(d.summary()['mean_current_A']+.1)<1e-9
    d.update(10,100,0,10); assert d.state=='SETTLE'
    a.target_abs_rpm=15; a.target_rel_pct=1; a.max_duty=10; a.cpr=2000; a.max_speed=133333
    assert abs(rpm_to_duty(998.0368421053)-20)<1e-9
    assert initial_duty(a,500)==10
    try: initial_duty(a,1000)
    except ValueError: pass
    else: raise AssertionError('Unsafe RPM accepted')
    assert trim_duty(a,500,450,10)==10
    assert trim_duty(a,500,550,9)<9
    d=Plateau(a); d.target=500
    assert not any(d.update(j/100,450,0,j/100) for j in range(400))
    d.reset(); assert any(d.update(j/100,490,-.1,j/100) for j in range(400))
    d.reset(); assert not any(d.update(j/100,520,0,j/100) for j in range(400))
    print('RPM calibration, envelope, trim and target-band tests passed.')
    print('Plateau detector tests passed (stationary, ramp, stable, gap).')
    print('Periodic scheduling and reported-current diagnostics tests passed.')
    print('Rolling-current self-test passed (zeros, signed values, gap, duplicate, reset, stale).')


def main():
    a=arguments()
    if a.estimate_rpm is not None:
        for rpm in a.estimate_rpm:
            try:
                duty=rpm_to_duty(rpm)
                print(f'{rpm:g} RPM -> {duty:.4f}% estimated duty (calibration only; not authorization)')
            except ValueError as exc: print(f'{rpm:g} RPM: {exc}')
        return 0
    if a.self_test: self_test(); return 0
    if a.replay: replay(a.replay,a.current_window,a.long_current_window); return 0
    # Reuse revised V5's readback reconciliation and protective preflight.
    a.duty=a.max_duty; a.rolling_window=a.current_window; a.settle=0
    c=v5.Controller(a.port)
    safety=v5.preflight(c,a)
    print(f'Unified V8.1 RPM: 100 Hz target | electrical interval {a.current_interval:g}s | current windows {a.current_window:g}s / {a.long_current_window:g}s')
    print('Direct controller speed only; V5 calculated/rolling RPM columns intentionally blank.')
    if not a.run:
        print('Read-only preflight. No motor commands sent.'); return 0
    return run(c,a,safety)


if __name__=='__main__':
    raise SystemExit(main())
