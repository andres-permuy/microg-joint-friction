#!/usr/bin/env python3
"""Phase 9B zero-only release lifecycle for combined acquisition.
No settings writes. Default: plan only. --self-test never opens a serial port.
Raw SDK replies are preserved in events.jsonl; frames.csv is a derived view.
Current is uncalibrated. Software checks do not replace independent protection.
"""
import argparse
import csv
import datetime as dt
import importlib.metadata
import json
import math
import os
from pathlib import Path
import signal
import statistics
import sys
import time
import uuid
from collections import deque

PORT = '/dev/serial/by-id/usb-Basicmicro_Inc._USB_Roboclaw_2x7A-if00'
ADDRESS = 128
CPR = 2000  # nominal, not calibrated
PERIOD = .01
SPEED_LIMIT = 150.0
MAX_DUTY = 5
MAX_DRIVE = 2.5
DEFAULT_MIN_CURRENT_CA = -99
MAX_CURRENT_CA = 178
RESEARCH_MIN_CURRENT_CA = -178  # software scope, not hardware qualification
REVISION = "3.3-research-current-envelope"
RELEASE_OBSERVE_S = 15.0
STANDSTILL_S = 1.0
POST_STANDSTILL_S = 2.0
TERMINAL_SPEED_RPM = 15.0
RELEASE_IDLE_DEADLINE_S = 1.0
IDLE = 0x03000000
ACTIVE = 0x02000000
EXPECTED = {'ReadVersion': ('USB Roboclaw 2x7A v4.4.9',),
            'ReadM1MaxCurrent': (178,199), 'GetPWMIdle': (0.0,False,1.0,False),
            'GetTimeout': (1.0,), 'ReadMinMaxMainVoltages': (207,244,0),
            'ReadEncoderModes': (0,0), 'ReadPinFunctions': (0,0,20,0,0)}
READS = {'ReadEncM1':2, 'ReadSpeedM1':2, 'ReadPWMs':2, 'ReadCurrents':2,
         'ReadMainBatteryVoltage':1, 'ReadError':1}

class Fault(RuntimeError): pass

class EarlyCurrentTrip(Fault): pass

def s32(n): return ((int(n)+2**31) % 2**32)-2**31

def raw_duty(d): return round(d*32767/100)

def speed_signed(n, status, *, allow_idle_direction_conflict=False):
    """Decode documented magnitude/direction and observed reverse signed wrap.

    Firmware 4.4.9 has returned both ordinary positive reverse magnitudes
    and uint32-encoded negative values with direction=1. Keep the raw word
    separately; never clamp speed to the operating envelope. A high-bit
    word with forward direction is inconsistent and fails closed by default.
    Only the experiment runner may admit this observed encoding during
    qualified electrical-idle settling; its sign is then ambiguous.
    """
    if type(n) is not int or type(status) is not int or status not in (0,1) or not 0 <= n < 2**32:
        raise Fault('unexpected speed reply')
    if n >= 2**31:
        if status != 1 and not allow_idle_direction_conflict:
            raise Fault('inconsistent signed speed and direction')
        return s32(n)
    return -n if status == 1 else n

class Journal:
    def __init__(self, root):
        self.root = root
        root.mkdir(parents=True, exist_ok=False)
        self.f = (root/'events.jsonl').open('x', buffering=1)
        self.slowest_log = None
    def log(self, kind, **data):
        start = time.monotonic_ns()
        line = json.dumps({'kind':kind, 'host_ns':start, **data}, allow_nan=False)+'\n'
        encoded = time.monotonic_ns()
        self.f.write(line)
        elapsed = time.monotonic_ns()-start
        if self.slowest_log is None or elapsed > self.slowest_log['elapsed_ns']:
            self.slowest_log = dict(kind=kind, start_ns=start, elapsed_ns=elapsed,
                                    encode_ns=encoded-start, write_ns=elapsed-(encoded-start))
    def finish(self, summary, rows):
        self.f.flush(); os.fsync(self.f.fileno()); self.f.close()
        summary['slowest_journal_event'] = self.slowest_log
        if rows:
            with (self.root/'frames.csv').open('x', newline='') as f:
                w=csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
        (self.root/'manifest.json').write_text(json.dumps(summary,indent=2,allow_nan=False)+'\n')

class Run:
    max_drive_frame_age_s = None
    # Legacy commissioning behavior remains the default. Experiment runners
    # may classify the extra commissioning margins as observations.
    speed_limit_rpm = SPEED_LIMIT
    max_duty_percent = MAX_DUTY
    release_observe_s = RELEASE_OBSERVE_S
    release_idle_deadline_s = RELEASE_IDLE_DEADLINE_S
    min_current_ca = DEFAULT_MIN_CURRENT_CA
    early_current_warning_only = False
    terminal_speed_warning_only = False
    idle_speed_direction_diagnostic = False
    release_accel_raw_s = None
    def __init__(self, rc, journal, target=80, hold=False, clock=time.monotonic, sleep=time.sleep):
        self.rc, self.j, self.clock, self.sleep = rc,journal,clock,sleep
        self.target,self.hold=target,hold
        self.rows=[]; self.t0=clock(); self.last=None; self.hist=deque()
        self.command=0; self.attempted=False; self.last_write=-1e9
        self.final_idle=False; self.breakaway=None; self.missed=0; self.next=clock()
        self.release_time=None; self.coast=[]; self.plateau=None; self.reverse_counts=0
        self.drive_start=None; self.release_start=None
        self.terminal_reversal=None; self.terminal_travel=0
        self.release_latched=False; self.fault_latched=False
        self.early_current_event=None; self.early_current_observations=0
        self.observation_error=None; self.observation_frames=0
        self.stop_confirmed_time=None; self.post_stop_complete_time=None
        self.settling_started=False; self.idle_qualified=False
        self.current_warning_count=0; self.terminal_speed_warning_count=0
        self.speed_direction_conflict_count=0
    def read(self,name,n):
        t=self.clock()
        try: r=getattr(self.rc,name)(ADDRESS)
        except Exception as e:
            self.j.log('read_failure',method=name,start_s=t,end_s=self.clock(),error=repr(e)); raise
        end=self.clock(); self.j.log('read',method=name,start_s=t,end_s=end,reply=r)
        if not isinstance(r,(tuple,list)) or len(r)!=n+1 or r[0] != True: raise Fault('invalid '+name+' reply')
        if end-t>.05: raise Fault('slow '+name)
        return tuple(r[1:]),(t+end)/2
    def write(self,d):
        if not 0<=d<=raw_duty(self.max_duty_percent): raise Fault('command out of bounds')
        if d and (self.release_latched or self.fault_latched): raise Fault('nonzero command after release or fault')
        t=self.clock(); self.attempted=True
        # Record intent before sending; never send a further nonzero after an exception.
        use_release_rate = d == 0 and self.release_latched and self.release_accel_raw_s is not None
        method = 'DutyAccelM1' if use_release_rate else 'DutyM1'
        self.j.log('command_intent',raw=d,start_s=t,method=method,
                   accel_raw_s=self.release_accel_raw_s if use_release_rate else None)
        try:
            # A synchronous intent write can itself use the remaining freshness budget.
            if d and self.max_drive_frame_age_s is not None and self.clock()-self.last['frame_start_s'] > self.max_drive_frame_age_s:
                raise Fault('Stale telemetry after logging nonzero intent')
            if use_release_rate:
                ack = self.rc.DutyAccelM1(ADDRESS, self.release_accel_raw_s, 0)
            else:
                ack = self.rc.DutyM1(ADDRESS,d)
        except Exception as e:
            self.j.log('command_failure',raw=d,error=repr(e)); raise
        end=self.clock(); self.j.log('command_ack',raw=d,start_s=t,end_s=end,ack=ack)
        if ack != True or end-t>.05: raise Fault('command failed or late')
        self.command=d; self.last_write=end
    def frame(self,phase):
        t=self.clock()
        if t<self.next: self.sleep(self.next-t)
        t=self.clock()
        if t-self.next>=PERIOD:
            skipped=int((t-self.next)/PERIOD); self.missed+=skipped; self.next+=skipped*PERIOD
        self.next+=PERIOD
        if self.last and t-self.last['frame_start_s']>.05: raise Fault('frame gap >50 ms')
        vals={}; stamps={}
        for name,n in READS.items(): vals[name],stamps[name]=self.read(name,n)
        end=self.clock()
        enc,es=vals['ReadEncM1']; sp,ss=vals['ReadSpeedM1']; pwm,pwm2=vals['ReadPWMs']; ca,ca2=vals['ReadCurrents']; v,=vals['ReadMainBatteryVoltage']; status,=vals['ReadError']
        te=stamps['ReadEncM1']; count=s32(enc)
        # A signed negative word and forward direction were observed together
        # during electrically idle terminal settling (2026-12-09). The signed
        # value is a magnitude proxy, not authoritative physical direction.
        # Keep strict decoding outside the already qualified zero-only state.
        idle_conflict_allowed = (self.idle_speed_direction_diagnostic and
            self.release_latched and self.idle_qualified and self.settling_started and
            phase in ('TERMINAL_SETTLING','POST_STANDSTILL') and self.command==0 and
            pwm==pwm2==0 and abs(ca)<=5 and abs(ca2)<=5 and status==IDLE)
        decoded_speed=speed_signed(sp,ss,allow_idle_direction_conflict=idle_conflict_allowed)
        srpm=decoded_speed*60/CPR
        if sp >= 2**31:
            self.j.log('reverse_speed_uint32_decoded',speed_raw=sp,speed_status_raw=ss,decoded_counts_per_s=decoded_speed,reported_rpm=srpm)
            if ss==0:
                self.speed_direction_conflict_count+=1
                self.j.log('idle_speed_direction_conflict',speed_raw=sp,speed_status_raw=ss,
                    decoded_counts_per_s=decoded_speed,reported_rpm=srpm,
                    encoder_raw=enc,encoder_status_raw=es,phase=phase,
                    policy='signed magnitude retained for hard overspeed; direction ambiguous; use encoder displacement')
        delta=0 if not self.last else s32(enc-self.last['encoder_raw'])
        pos=count if not self.last else self.last['unwrapped_count']+delta
        interval=None if not self.last else te-self.last['encoder_time_s']
        irpm=None if interval is None else delta*60/(CPR*interval)
        self.hist.append((te,pos))
        while len(self.hist)>1 and te-self.hist[1][0]>=.10: self.hist.popleft()
        span=te-self.hist[0][0]
        roll=(pos-self.hist[0][1])*60/(CPR*span) if span>=.07 else None
        row={'phase':phase,'time_s':te-self.t0,'frame_start_s':t,'frame_end_s':end,'encoder_time_s':te,'encoder_raw':enc,'encoder_status_raw':es,'encoder_count':count,'unwrapped_count':pos,'delta_count':delta,'actual_dt_s':interval,'calculated_rpm':irpm,'rolling_rpm':roll,'speed_raw':sp,'speed_status_raw':ss,'reported_rpm':srpm,'speed_time_s':stamps['ReadSpeedM1'],'command_raw':self.command,'commanded_duty_percent':self.command*100/32767,'reported_pwm':pwm,'pwm_m2':pwm2,'pwm_time_s':stamps['ReadPWMs'],'current_raw_ca':ca,'current_m2_raw_ca':ca2,'current_A':ca/100,'current_time_s':stamps['ReadCurrents'],'voltage_raw_dv':v,'voltage_V':v/10,'voltage_time_s':stamps['ReadMainBatteryVoltage'],'status_raw':status,'status_time_s':stamps['ReadError']}
        self.rows.append(row); self.last=row; self.j.log('frame',**row)
        if end-t>.05 or (interval is not None and not 0<interval<=.05): raise Fault('telemetry timing limit')
        if status not in (IDLE,ACTIVE): raise Fault(f'controller status {status:#010x}')
        violations=[]
        if not 217<=v<=244:
            violations.append(f'bus voltage {v/10:.1f} V outside [21.7, 24.4] V')
        if not self.min_current_ca<=ca<=MAX_CURRENT_CA:
            violations.append(f'M1 reported current {ca/100:.2f} A outside [{self.min_current_ca/100:.2f}, {MAX_CURRENT_CA/100:.2f}] A')
        if violations:
            self.j.log('electrical_cutoff',violations=violations,frame=row,
                       current_cutoffs_A=[self.min_current_ca/100,MAX_CURRENT_CA/100],voltage_window_V=[21.7,24.4])
            raise Fault('electrical cutoff: '+'; '.join(violations))
        if pwm2!=0 or abs(ca2)>5: raise Fault('unexpected M2 activity')
        if pwm<0 or pwm>raw_duty(self.max_duty_percent)+1: raise Fault('unexpected applied PWM')
        if max(abs(srpm),abs(irpm or 0),abs(roll or 0))>=self.speed_limit_rpm:
            self.j.log('speed_cutoff',frame=row,limit_rpm=self.speed_limit_rpm)
            raise Fault(f'speed cutoff: instantaneous={irpm or 0:.2f}, rolling={roll or 0:.2f}, controller={srpm:.2f} RPM; limit={self.speed_limit_rpm:.2f} RPM')
        self.check_reversal(row)
        if ca<=-80 or ca>=160:
            if self.early_current_warning_only and not self.fault_latched:
                self.current_warning_count+=1
                self.j.log('commissioning_current_margin',frame=row)
                return row
            if not self.fault_latched:
                self.early_current_event=row.copy()
                raise EarlyCurrentTrip('current near existing cutoff')
            self.early_current_observations+=1
            self.j.log('early_current_still_present',frame=row)
        return row
    def check_reversal(self,r):
        phase=r['phase']; delta=r['delta_count']; srpm=r['reported_rpm']
        if phase=='PREFLIGHT': return
        # After qualified electrical idle, a low-speed direction change is
        # evidence of settling, not a new drive request. Keep all raw samples.
        speed=max(abs(srpm),abs(r['rolling_rpm'] or 0),abs(r['calculated_rpm'] or 0))
        if self.idle_qualified and not self.electrical_idle(r):
            raise Fault('electrical activity resumed after qualified idle')
        if self.settling_started:
            self.terminal_travel+=abs(delta)
            if not self.electrical_idle(r): raise Fault('electrical activity during terminal settling')
            self.check_terminal_speed(r,speed,'terminal settling speed limit')
            if self.terminal_reversal is None and (delta<0 or srpm<0):
                self.terminal_reversal=r.copy()
                self.j.log('terminal_reversal_review',frame=r,policy='zero-only bounded settling')
            return
        self.reverse_counts=max(0,self.reverse_counts-delta)
        if (phase in ('COAST_CANDIDATE','FAULT_OBSERVE') and self.idle_qualified
                and self.electrical_idle(r) and (delta<0 or srpm<0)):
            self.check_terminal_speed(r,speed,'reverse speed outside terminal settling envelope')
            self.terminal_reversal=r.copy(); self.terminal_travel=abs(delta)
            self.settling_started=True
            self.j.log('terminal_reversal_review',frame=r,
                       policy='end forward interval; zero-only bounded settling')
            return
        if self.reverse_counts>=5 or srpm<-5: raise Fault('unexpected reversal')
    def check_terminal_speed(self,row,speed,reason):
        if speed <= TERMINAL_SPEED_RPM: return
        if not self.terminal_speed_warning_only: raise Fault(reason)
        self.terminal_speed_warning_count+=1
        self.j.log('terminal_speed_diagnostic',frame=row,speed_rpm=speed)
    @staticmethod
    def electrical_idle(r):
        return (r['command_raw']==0 and r['reported_pwm']==r['pwm_m2']==0
                and abs(r['current_raw_ca'])<=5 and abs(r['current_m2_raw_ca'])<=5
                and r['status_raw']==IDLE)
    @classmethod
    def stationary(cls,r):
        return cls.electrical_idle(r) and r['delta_count']==0 and r['reported_rpm']==0
    def preflight(self):
        for name,expected in EXPECTED.items():
            got,_=self.read(name,len(expected))
            if name=='ReadVersion': got=(got[0].strip(),)
            if got!=expected: raise Fault(f'configuration mismatch {name}: {got!r}')
        self.next=self.clock(); start=self.clock()
        while self.clock()-start<.35:
            if not self.stationary(self.frame('PREFLIGHT')): raise Fault('not stationary at preflight')
        self.final_idle=True
    def drive(self):
        base=self.last['unwrapped_count']; self.final_idle=False
        self.drive_start=self.clock(); level=3; self.write(raw_duty(level)); stage=self.clock()
        moving=False; plateau=deque()
        while True:
            if self.clock()-self.drive_start>=MAX_DRIVE: return 'drive_time_cap'
            r=self.frame('DRIVE'); now=self.clock(); rpm=r['rolling_rpm'] or 0
            if self.breakaway is None and r['unwrapped_count']-base>=20 and rpm>=5:
                self.breakaway={'time_s':r['time_s'],'command_raw':self.command,'reported_pwm':r['reported_pwm'],'displacement_counts':r['unwrapped_count']-base,'rolling_rpm':rpm}
                self.j.log('breakaway_screen',**self.breakaway)
            moving=self.breakaway is not None
            if now-stage>=.35 and abs(r['reported_pwm']-self.command)>1:
                raise Fault('applied PWM did not reach commanded step')
            if max(rpm,r['reported_rpm'],r['calculated_rpm'] or 0)>=self.target:
                if not self.hold: return 'target_release'
                # Hold mode only holds if near target, never increases above it.
                if max(rpm,r['reported_rpm'])>=min(self.target+15,115): return 'hold_speed_margin_release'
            if moving and rpm>=15 and abs(r['reported_pwm']-self.command)<=1:
                plateau.append((r['encoder_time_s'],rpm))
                while plateau and plateau[-1][0]-plateau[0][0]>1.05: plateau.popleft()
                if len(plateau)>=90 and plateau[-1][0]-plateau[0][0]>=1:
                    vv=[p[1] for p in plateau]; mean=statistics.mean(vv)
                    if statistics.pstdev(vv)<=max(1,.01*mean) and abs(vv[-1]-vv[0])<=2:
                        self.plateau={'duration_s':plateau[-1][0]-plateau[0][0],'mean_rpm':mean,'sd_rpm':statistics.pstdev(vv),'duty_raw':self.command}
                        if self.hold: return 'plateau_screen_complete'
            else: plateau.clear()
            if now-stage>=.5 and moving and rpm<5: return 'motion_lost_release'
            if now-stage>=.5 and not moving:
                if level==MAX_DUTY:
                    return 'no_breakaway_at_cap'
                level+=1; self.write(raw_duty(level)); stage=self.clock(); plateau.clear()
            elif now-self.last_write>=.10: self.write(self.command)
    def observe_stop(self, fault_only=False):
        """Observe zero-duty stopping; no commands at all after a fault ACK.

        Any new hard fault, loss of telemetry, or expired deadline ends capture.
        A confirmed reported stop never clears a latched fault.
        """
        idle_since=None; stopped_since=None; seen_idle=False
        self.idle_qualified=False
        started=self.release_time if self.release_time is not None else self.clock()
        while self.clock()-started<self.release_observe_s:
            phase=('FAULT_OBSERVE' if fault_only else
                   'POST_STANDSTILL' if self.stop_confirmed_time is not None else
                   'TERMINAL_SETTLING' if self.settling_started else
                   'COAST_CANDIDATE' if self.idle_qualified else 'RELEASE')
            r=self.frame(phase); now=self.clock()
            if fault_only: self.observation_frames+=1
            if self.electrical_idle(r):
                if idle_since is None: idle_since=now
                seen_idle=True
                if now-idle_since>=.10: self.idle_qualified=True
                if phase=='COAST_CANDIDATE' and not self.settling_started:
                    self.coast.append(r)
            else:
                if seen_idle or self.settling_started: raise Fault('electrical activity resumed after observed idle')
                idle_since=None; self.idle_qualified=False
                if now-started>=self.release_idle_deadline_s: raise Fault('electrical release deadline exceeded')
            if self.stationary(r) and self.idle_qualified:
                if stopped_since is None:
                    stopped_since=now; self.settling_started=True
                if now-stopped_since>=STANDSTILL_S and self.stop_confirmed_time is None:
                    self.stop_confirmed_time=now-self.t0
                    self.j.log('reported_standstill_confirmed',time_s=self.stop_confirmed_time)
                if now-stopped_since>=STANDSTILL_S+POST_STANDSTILL_S:
                    self.final_idle=True; self.post_stop_complete_time=now-self.t0
                    return
            else:
                if self.stop_confirmed_time is not None:
                    self.j.log('reported_standstill_interrupted',time_s=now-self.t0)
                    self.stop_confirmed_time=None
                stopped_since=None
            if not fault_only and now-self.last_write>=.10: self.write(0)
        raise Fault('release/standstill observation timeout')
    def release(self):
        self.release_start=self.last.copy(); self.release_latched=True
        self.write(0); self.release_time=self.clock()
        self.observe_stop()
    def emergency_zero(self):
        # Never let failing logging prevent the emergency zero attempt.
        try:
            t=self.clock()
            try: self.j.log('fault_zero_intent',raw=0,start_s=t)
            except Exception: pass
            ack=self.rc.DutyM1(ADDRESS,0); end=self.clock()
            ok=bool(ack==True and end-t<=.05)
            try: self.j.log('fault_zero_ack',raw=0,start_s=t,end_s=end,ack=ack)
            except Exception: pass
            if ok: self.command=0; self.last_write=end
            return ok
        except BaseException as e:
            try: self.j.log('stop_failure',error=repr(e))
            except Exception: pass
            return False
    def execute(self, live):
        outcome='fault'; reason=None; stop_ack=None
        try:
            self.preflight()
            if live:
                reason=self.drive(); self.j.log('release_reason',reason=reason); self.release()
                outcome='terminal_reversal_review' if self.terminal_reversal is not None else 'complete' if self.breakaway else ('motion_observed_without_breakaway_screen' if any(abs(r['reported_rpm'])>=5 or abs(r['rolling_rpm'] or 0)>=5 for r in self.rows if r['phase']!='PREFLIGHT') else 'no_breakaway')
            else: outcome='stationary_pass'
        except BaseException as e:
            reason=f'{type(e).__name__}: {e}'; self.final_idle=False
            self.fault_latched=True; self.release_latched=True
            if self.attempted: stop_ack=self.emergency_zero()
            try: self.j.log('fault',reason=reason,zero_ack=stop_ack)
            except Exception: pass
            # Only the conservative early trip permits best-effort read-only
            # observation, after a timely acknowledged zero. No retry/rearm.
            # Hard limits, timing, status, reversal and sensor guards stay live.
            if isinstance(e,EarlyCurrentTrip) and stop_ack:
                if self.release_time is None:
                    self.release_time=self.clock(); self.release_start=self.early_current_event
                self.stop_confirmed_time=None
                try:
                    self.observe_stop(fault_only=True)
                except BaseException as obs:
                    self.final_idle=False
                    self.observation_error=f'{type(obs).__name__}: {obs}'
                    try: self.j.log('fault_observation_ended',reason=self.observation_error)
                    except Exception: pass
        # Only first uninterrupted moving subset; not a Phase 5C/8A accepted interval.
        contiguous=[]
        for r in self.coast:
            if (r['rolling_rpm'] or 0)>=5 and r['reported_rpm']>=0:
                contiguous.append(r)
            elif contiguous: break
        duration=contiguous[-1]['time_s']-contiguous[0]['time_s'] if len(contiguous)>1 else 0
        span=max((r['rolling_rpm'] for r in contiguous),default=0)-min((r['rolling_rpm'] for r in contiguous),default=0)
        duty_summary=[]
        for duty in sorted({3,4,5,getattr(self,"duty_percent",5)}):
            raw=raw_duty(duty); rows=[r for r in self.rows if r['phase']=='DRIVE' and r['command_raw']==raw]; full=[r for r in rows if abs(r['reported_pwm']-raw)<=1]
            if rows:
                duty_summary.append({'requested_duty_percent':duty,'drive_frames':len(rows),'full_pwm_frames':len(full),'net_encoder_counts':sum(r['delta_count'] for r in rows),'peak_reported_rpm':max(r['reported_rpm'] for r in rows),'full_pwm_current_mean_A':statistics.mean(r['current_A'] for r in full) if full else None,'full_pwm_current_min_A':min((r['current_A'] for r in full),default=None),'full_pwm_current_max_A':max((r['current_A'] for r in full),default=None)})
        return {'revision':REVISION,'fault_latched':self.fault_latched,'early_current_event':self.early_current_event,'early_current_observations':self.early_current_observations,'fault_observation_frames':self.observation_frames,'fault_observation_error':self.observation_error,'reported_standstill_confirmed_time_s':self.stop_confirmed_time,'post_standstill_complete_time_s':self.post_stop_complete_time,'release_observation_cap_s':self.release_observe_s,'standstill_dwell_s':STANDSTILL_S,'post_standstill_dwell_s':POST_STANDSTILL_S,'terminal_speed_limit_rpm':TERMINAL_SPEED_RPM,'electrical_release_deadline_s':self.release_idle_deadline_s,'terminal_reversal':self.terminal_reversal,'terminal_travel_counts':self.terminal_travel,'duty_summary':duty_summary,'release_start':self.release_start,'outcome':outcome,'reason':reason,'mode':'live' if live else 'stationary','final_idle_verified':self.final_idle,'fault_zero_ack':stop_ack,'breakaway_screen':self.breakaway,'plateau_screen':self.plateau,'frames':len(self.rows),'missed_slots':self.missed,'peak_abs_reported_rpm':max((abs(r['reported_rpm']) for r in self.rows),default=0),'peak_abs_rolling_rpm':max((abs(r['rolling_rpm'] or 0) for r in self.rows),default=0),'current_min_A':min((r['current_A'] for r in self.rows),default=None),'current_max_A':max((r['current_A'] for r in self.rows),default=None),'voltage_min_V':min((r['voltage_V'] for r in self.rows),default=None),'voltage_max_V':max((r['voltage_V'] for r in self.rows),default=None),'coast_screen':{'moving_samples':len(contiguous),'duration_s':duration,'speed_span_rpm':span,'baseline_length_screen':len(contiguous)>=30 and duration>=.5 and span>=10,'stribeck_length_screen':len(contiguous)>=60 and duration>=1 and span>=20,'passive_coast_verified':False,'screen_only':True},'nominal_cpr':CPR,'target_release_rpm':self.target,'max_drive_s':MAX_DRIVE,'max_duty_percent':self.max_duty_percent,'speed_trip_rpm':self.speed_limit_rpm,'current_cutoffs_A':[self.min_current_ca/100,MAX_CURRENT_CA/100],'early_current_trip_A':[-.8,1.6],'voltage_window_V':[21.7,24.4],'current_calibrated':False,'hold_mode':self.hold}


# Reuse the original deterministic test fixtures (not hardware models).
from experiment_scripts.motor_commissioning_v2 import FakeClock, FakeController, MemoryJournal
