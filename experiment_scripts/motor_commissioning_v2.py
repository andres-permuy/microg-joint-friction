#!/usr/bin/env python3
"""Bounded M1 commissioning, standalone until native branch integration.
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
REVISION = "2-terminal-settling"
IDLE = 0x03000000
ACTIVE = 0x02000000
EXPECTED = {'ReadVersion': ('USB Roboclaw 2x7A v4.4.9',),
            'ReadM1MaxCurrent': (178,199), 'GetPWMIdle': (0.0,False,1.0,False),
            'GetTimeout': (1.0,), 'ReadMinMaxMainVoltages': (207,244,0),
            'ReadEncoderModes': (0,0), 'ReadPinFunctions': (0,0,20,0,0)}
READS = {'ReadEncM1':2, 'ReadSpeedM1':2, 'ReadPWMs':2, 'ReadCurrents':2,
         'ReadMainBatteryVoltage':1, 'ReadError':1}

class Fault(RuntimeError): pass

def s32(n): return ((int(n)+2**31) % 2**32)-2**31

def raw_duty(d): return round(d*32767/100)

def speed_signed(n, status):
    if status not in (0,1) or not 0 <= n < 2**32: raise Fault('unexpected speed reply')
    return -n if status == 1 else n

class Journal:
    def __init__(self, root):
        self.root = root
        root.mkdir(parents=True, exist_ok=False)
        self.f = (root/'events.jsonl').open('x', buffering=1)
    def log(self, kind, **data):
        self.f.write(json.dumps({'kind':kind, 'host_ns':time.monotonic_ns(), **data}, allow_nan=False)+'\n')
    def finish(self, summary, rows):
        self.f.flush(); os.fsync(self.f.fileno()); self.f.close()
        if rows:
            with (self.root/'frames.csv').open('x', newline='') as f:
                w=csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
        (self.root/'manifest.json').write_text(json.dumps(summary,indent=2,allow_nan=False)+'\n')

class Run:
    def __init__(self, rc, journal, target=80, hold=False, clock=time.monotonic, sleep=time.sleep):
        self.rc, self.j, self.clock, self.sleep = rc,journal,clock,sleep
        self.target,self.hold=target,hold
        self.rows=[]; self.t0=clock(); self.last=None; self.hist=deque()
        self.command=0; self.attempted=False; self.last_write=-1e9
        self.final_idle=False; self.breakaway=None; self.missed=0; self.next=clock()
        self.release_time=None; self.coast=[]; self.plateau=None; self.reverse_counts=0
        self.drive_start=None; self.release_start=None
        self.terminal_reversal=None; self.terminal_travel=0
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
        if not 0<=d<=raw_duty(MAX_DUTY): raise Fault('command out of bounds')
        if d and self.terminal_reversal is not None: raise Fault('nonzero command after terminal reversal')
        t=self.clock(); self.attempted=True
        # Record intent before sending; never send a further nonzero after an exception.
        self.j.log('command_intent',raw=d,start_s=t)
        try: ack=self.rc.DutyM1(ADDRESS,d)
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
        te=stamps['ReadEncM1']; count=s32(enc); srpm=speed_signed(sp,ss)*60/CPR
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
        if not 217<=v<=244 or not -99<=ca<=178: raise Fault('electrical cutoff')
        if pwm2!=0 or abs(ca2)>5: raise Fault('unexpected M2 activity')
        if pwm<0 or pwm>raw_duty(MAX_DUTY)+1: raise Fault('unexpected applied PWM')
        # Preserve prior cutoffs, add conservative early current margin.
        if ca<=-80 or ca>=160: raise Fault('current near existing cutoff')
        if max(abs(srpm),abs(irpm or 0),abs(roll or 0))>=SPEED_LIMIT: raise Fault('speed cutoff')
        self.check_reversal(row)
        return row
    def check_reversal(self,r):
        phase=r['phase']; delta=r['delta_count']; srpm=r['reported_rpm']
        roll=r['rolling_rpm']; irpm=r['calculated_rpm']
        # Terminal settling is an explicit review event, not a valid coast
        # sample or a permission to rearm. All general frame checks run first.
        exact_idle=(r['command_raw']==0 and r['reported_pwm']==0
                    and r['pwm_m2']==0 and r['current_raw_ca']==0
                    and r['current_m2_raw_ca']==0 and r['status_raw']==IDLE)
        if self.terminal_reversal is not None:
            self.terminal_travel+=abs(delta)
            if (phase!='TERMINAL_SETTLING' or not exact_idle
                or abs(delta)>1 or self.terminal_travel>2
                or roll is None or abs(roll)>8
                or irpm is None or abs(irpm)>4 or abs(srpm)>15):
                raise Fault('motion or electrical activity after terminal reversal')
            return
        if phase=='PREFLIGHT': return
        self.reverse_counts=max(0,self.reverse_counts-delta)
        if self.reverse_counts<5 and srpm>=-5: return
        # Narrow case observed twice: one count backward after qualified
        # electrical idle, with low recent count-derived speed.
        recent=self.rows[-4:-1]
        if (phase=='COAST_CANDIDATE' and exact_idle and delta==-1
            and self.reverse_counts==1 and len(self.coast)>=10
            and roll is not None and 0<=roll<=8
            and irpm is not None and abs(irpm)<=4 and -15<=srpm<-5
            and len(recent)==3 and all(0<=x['delta_count']<=3
                                      and x['phase']=='COAST_CANDIDATE'
                                      and self.electrical_idle(x) for x in recent)):
            self.terminal_reversal=r.copy()
            self.terminal_travel=1
            self.j.log('terminal_reversal_review',frame=r,
                       policy='coast ends; bounded zero-only settling; operator review')
            return
        raise Fault('unexpected reversal')
    @staticmethod
    def electrical_idle(r):
        return r['reported_pwm']==0 and abs(r['current_raw_ca'])<=5 and r['status_raw']==IDLE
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
    def release(self):
        self.release_start=self.last.copy(); self.write(0); self.release_time=self.clock(); idle_since=None; stopped_since=None
        while self.clock()-self.release_time<5:
            phase=('TERMINAL_SETTLING' if self.terminal_reversal is not None else
                   'COAST_CANDIDATE' if idle_since is not None and self.clock()-idle_since>=.10 else 'RELEASE')
            r=self.frame(phase); now=self.clock()
            if self.electrical_idle(r):
                if idle_since is None: idle_since=now
                if r['phase']=='COAST_CANDIDATE' and self.terminal_reversal is None: self.coast.append(r)
            else:
                if self.coast: raise Fault('electrical activity resumed after coast candidate')
                idle_since=None
            if self.terminal_reversal is not None and r['phase']=='COAST_CANDIDATE':
                self.write(0); stopped_since=None
            if self.stationary(r):
                if stopped_since is None: stopped_since=now
                if now-stopped_since>=.30:
                    self.final_idle=True; return
            else: stopped_since=None
            if now-self.last_write>=.10: self.write(0)
        raise Fault('release/standstill timeout')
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
            # One best-effort zero; do not resume/rearm; independent stop if unverified.
            if self.attempted:
                # Never let a failing journal prevent the emergency zero attempt.
                try:
                    t=self.clock(); ack=self.rc.DutyM1(ADDRESS,0); end=self.clock()
                    stop_ack=bool(ack == True and end-t<=.05)
                    try: self.j.log('fault_zero_ack',raw=0,start_s=t,end_s=end,ack=ack)
                    except Exception: pass
                except BaseException as stop_error:
                    stop_ack=False
                    try: self.j.log('stop_failure',error=repr(stop_error))
                    except Exception: pass
            if self.attempted and isinstance(self.j,Journal):
                print('FAULT: '+reason+'; independent stop required, idle unverified.',file=sys.stderr,flush=True)
            try: self.j.log('fault',reason=reason,zero_ack=stop_ack)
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
        for duty in (3,4,5):
            raw=raw_duty(duty); rows=[r for r in self.rows if r['phase']=='DRIVE' and r['command_raw']==raw]; full=[r for r in rows if abs(r['reported_pwm']-raw)<=1]
            if rows:
                duty_summary.append({'requested_duty_percent':duty,'drive_frames':len(rows),'full_pwm_frames':len(full),'net_encoder_counts':sum(r['delta_count'] for r in rows),'peak_reported_rpm':max(r['reported_rpm'] for r in rows),'full_pwm_current_mean_A':statistics.mean(r['current_A'] for r in full) if full else None,'full_pwm_current_min_A':min((r['current_A'] for r in full),default=None),'full_pwm_current_max_A':max((r['current_A'] for r in full),default=None)})
        return {'revision':REVISION,'terminal_reversal':self.terminal_reversal,'terminal_travel_counts':self.terminal_travel,'duty_summary':duty_summary,'release_start':self.release_start,'outcome':outcome,'reason':reason,'mode':'live' if live else 'stationary','final_idle_verified':self.final_idle,'fault_zero_ack':stop_ack,'breakaway_screen':self.breakaway,'plateau_screen':self.plateau,'frames':len(self.rows),'missed_slots':self.missed,'peak_abs_reported_rpm':max((abs(r['reported_rpm']) for r in self.rows),default=0),'peak_abs_rolling_rpm':max((abs(r['rolling_rpm'] or 0) for r in self.rows),default=0),'current_min_A':min((r['current_A'] for r in self.rows),default=None),'current_max_A':max((r['current_A'] for r in self.rows),default=None),'voltage_min_V':min((r['voltage_V'] for r in self.rows),default=None),'voltage_max_V':max((r['voltage_V'] for r in self.rows),default=None),'coast_screen':{'moving_samples':len(contiguous),'duration_s':duration,'speed_span_rpm':span,'baseline_length_screen':len(contiguous)>=30 and duration>=.5 and span>=10,'stribeck_length_screen':len(contiguous)>=60 and duration>=1 and span>=20,'passive_coast_verified':False,'screen_only':True},'nominal_cpr':CPR,'target_release_rpm':self.target,'max_drive_s':MAX_DRIVE,'max_duty_percent':MAX_DUTY,'speed_trip_rpm':SPEED_LIMIT,'current_cutoffs_A':[-.99,1.78],'early_current_trip_A':[-.8,1.6],'voltage_window_V':[21.7,24.4],'current_calibrated':False,'hold_mode':self.hold}

class FakeClock:
    def __init__(self): self.t=0.
    def __call__(self): return self.t
    def sleep(self,s): self.t+=max(0,s)

class FakeController:
    """Deterministic mock, not a motor model or hardware qualification."""
    def __init__(self,c,scenario):
        self.c=c; self.scenario=scenario; self.last=c(); self.cmd=0; self.pwm=0.; self.rpm=0.; self.pos=-12949.; self.writes=[]; self.did_drive=False
    def advance(self):
        self.c.sleep(.00035); now=self.c(); d=now-self.last; self.last=now
        self.pwm+=max(-6553.4*d,min(6553.4*d,self.cmd-self.pwm))
        if self.scenario=='stall': target=0
        else: target=max(0,(self.pwm-1100)/14)
        if self.scenario=='overspeed' and self.did_drive: self.rpm=200; target=200
        if self.scenario=='reverse' and self.did_drive: target=-60
        if self.pwm>1: self.rpm+=(target-self.rpm)*min(1,d/.08)
        else: self.rpm=max(0,self.rpm-55*d)
        self.pos+=self.rpm*CPR/60*d
    def DutyM1(self,a,d):
        self.advance(); self.writes.append(d)
        if d: self.did_drive=True
        if d and self.scenario=='ack_failure': return False
        if not d and self.scenario=='zero_failure': return False
        self.cmd=d; return True
    def __getattr__(self,name):
        if name not in EXPECTED and name not in READS: raise AttributeError(name)
        def read(a):
            self.advance()
            if name in EXPECTED:
                v=EXPECTED[name]
                if name=='GetTimeout' and self.scenario=='bad_config': v=(0.,)
                return (True,*v)
            if name=='ReadEncM1':
                if self.did_drive and self.scenario=='slow_read': self.c.sleep(.06)
                return (True,round(self.pos)%2**32,0)
            if name=='ReadSpeedM1': return (True,round(abs(self.rpm)*CPR/60),int(self.rpm<0))
            if name=='ReadPWMs': return (True,0 if self.scenario=='pwm_mismatch' else round(self.pwm),0)
            if name=='ReadCurrents': return (True,-90 if self.did_drive and self.scenario=='current' else (-45 if self.pwm>1 else 0),0)
            if name=='ReadMainBatteryVoltage': return (True,245 if self.did_drive and self.scenario=='voltage' else 242)
            if name=='ReadError':
                if self.did_drive and self.scenario in ('disconnect','zero_failure'): raise OSError('simulated disconnect')
                return (True,0x23070000 if self.did_drive and self.scenario=='status' else (ACTIVE if self.pwm>1 else IDLE))
        return read

class MemoryJournal:
    def __init__(self): self.events=[]
    def log(self,kind,**data): self.events.append((kind,data))

def self_test():
    import unittest
    class Checks(unittest.TestCase):
        def run_case(self,scenario,live=True,hold=False):
            c=FakeClock(); rc=FakeController(c,scenario); j=MemoryJournal(); run=Run(rc,j,target=30,hold=hold,clock=c,sleep=c.sleep)
            result=run.execute(live); return result,rc,j,run
        def test_normal(self):
            m,rc,j,r=self.run_case('normal'); self.assertEqual(m['outcome'],'complete',m); self.assertTrue(m['final_idle_verified']); self.assertIsNotNone(m['breakaway_screen']); self.assertEqual(rc.writes[-1],0); self.assertFalse(m['coast_screen']['passive_coast_verified'])
        def test_stall(self):
            m,rc,j,r=self.run_case('stall'); self.assertEqual(m['outcome'],'no_breakaway',m); self.assertTrue(m['final_idle_verified']); self.assertEqual(max(rc.writes),raw_duty(5)); self.assertLessEqual(r.release_time-r.drive_start,MAX_DRIVE+.05)
        def test_stationary(self):
            m,rc,_,_=self.run_case('normal',False); self.assertEqual(m['outcome'],'stationary_pass'); self.assertEqual(rc.writes,[])
        def test_bad_config(self):
            m,rc,_,_=self.run_case('bad_config'); self.assertEqual(m['outcome'],'fault'); self.assertEqual(rc.writes,[])
        def test_faults(self):
            for scenario in ('current','voltage','status','disconnect','overspeed','reverse','ack_failure','pwm_mismatch','slow_read'):
                with self.subTest(scenario=scenario):
                    m,rc,j,r=self.run_case(scenario); self.assertEqual(m['outcome'],'fault',m); self.assertFalse(m['final_idle_verified']); self.assertEqual(rc.writes[-1],0); self.assertTrue(m['fault_zero_ack']); self.assertTrue(any(k=='fault' for k,_ in j.events))
        def test_failed_stop(self):
            m,rc,j,r=self.run_case('zero_failure'); self.assertEqual(m['outcome'],'fault'); self.assertFalse(m['fault_zero_ack']); self.assertFalse(m['final_idle_verified'])
        def test_signed_wrap(self):
            self.assertEqual(s32(4294954347),-12949); self.assertEqual(s32(0-4294967295),1); self.assertEqual(speed_signed(100,1),-100)
        def terminal_fixture(self):
            c=FakeClock(); rc=FakeController(c,'normal'); j=MemoryJournal()
            run=Run(rc,j,clock=c,sleep=c.sleep)
            row={'phase':'COAST_CANDIDATE','delta_count':1,'reported_rpm':12.,
                 'rolling_rpm':6.,'calculated_rpm':3.,'command_raw':0,
                 'reported_pwm':0,'pwm_m2':0,'current_raw_ca':0,
                 'current_m2_raw_ca':0,'status_raw':IDLE}
            run.coast=[row.copy() for _ in range(15)]
            event=dict(row,delta_count=-1,reported_rpm=-10.26,calculated_rpm=-2.98,rolling_rpm=3.30)
            run.rows=run.coast+[event]
            return run,rc,j,event
        def test_terminal_reversal_review(self):
            r,rc,j,e=self.terminal_fixture()
            r.check_reversal(e)
            self.assertEqual(r.terminal_reversal,e)
            self.assertEqual(r.terminal_travel,1)
            self.assertTrue(any(k=='terminal_reversal_review' for k,_ in j.events))
            with self.assertRaises(Fault): r.write(1)
            stopped=dict(e,phase='TERMINAL_SETTLING',delta_count=0,reported_rpm=0.,rolling_rpm=0.,calculated_rpm=0.)
            for _ in range(40): r.check_reversal(stopped)
            self.assertTrue(r.stationary(stopped))
            self.assertEqual(rc.writes,[])
        def test_terminal_reversal_rejects_other_cases(self):
            for changes in ({'phase':'DRIVE'},{'phase':'RELEASE'},{'reported_pwm':1},
                            {'current_raw_ca':-1},{'delta_count':-2},
                            {'rolling_rpm':9.},{'reported_rpm':-16.},
                            {'calculated_rpm':-5.}):
                with self.subTest(changes=changes):
                    r,rc,j,e=self.terminal_fixture()
                    with self.assertRaises(Fault): r.check_reversal(dict(e,**changes))
                    self.assertIsNone(r.terminal_reversal)
        def test_terminal_release_integration(self):
            c=FakeClock(); rc=FakeController(c,'normal'); j=MemoryJournal()
            r=Run(rc,j,clock=c,sleep=c.sleep)
            base={'phase':'DRIVE','delta_count':1,'reported_rpm':12.,
                  'rolling_rpm':6.,'calculated_rpm':3.,'command_raw':0,
                  'reported_pwm':0,'pwm_m2':0,'current_raw_ca':0,
                  'current_m2_raw_ca':0,'status_raw':IDLE}
            r.last=base.copy()
            def scripted_frame(phase):
                c.sleep(.01)
                row=dict(base,phase=phase)
                if phase=='COAST_CANDIDATE' and len(r.coast)==15:
                    row.update(delta_count=-1,reported_rpm=-10.26,
                               rolling_rpm=3.30,calculated_rpm=-2.98)
                elif phase=='TERMINAL_SETTLING':
                    row.update(delta_count=0,reported_rpm=0.,
                               rolling_rpm=0.,calculated_rpm=0.)
                r.rows.append(row); r.last=row
                r.check_reversal(row)
                return row
            r.frame=scripted_frame
            r.release()
            self.assertTrue(r.final_idle)
            self.assertIsNotNone(r.terminal_reversal)
            self.assertEqual(len(r.coast),15)
            self.assertTrue(all(x['delta_count']>=0 for x in r.coast))
            self.assertTrue(all(x==0 for x in rc.writes))
            self.assertGreaterEqual(sum(x['phase']=='TERMINAL_SETTLING' for x in r.rows),30)
        def test_terminal_settling_faults(self):
            for changes in ({'reported_pwm':1},{'current_raw_ca':-1},
                            {'delta_count':-2},{'reported_rpm':-16.},
                            {'rolling_rpm':9.},{'phase':'DRIVE'}):
                with self.subTest(changes=changes):
                    r,rc,j,e=self.terminal_fixture(); r.check_reversal(e)
                    row=dict(e,phase='TERMINAL_SETTLING',delta_count=0,reported_rpm=0.,rolling_rpm=0.,calculated_rpm=0.)
                    with self.assertRaises(Fault): r.check_reversal(dict(row,**changes))
            r,rc,j,e=self.terminal_fixture(); r.check_reversal(e)
            row=dict(e,phase='TERMINAL_SETTLING')
            r.check_reversal(row)
            with self.assertRaises(Fault): r.check_reversal(row)
        def test_hold_bounded(self):
            m,rc,j,r=self.run_case('normal',hold=True); self.assertEqual(m['outcome'],'complete',m); self.assertTrue(m['final_idle_verified']); self.assertLessEqual(r.release_time-r.drive_start,MAX_DRIVE+.05)
    suite=unittest.defaultTestLoader.loadTestsFromTestCase(Checks)
    return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1

def main():
    p=argparse.ArgumentParser(description=__doc__)
    modes=p.add_mutually_exclusive_group(); modes.add_argument('--self-test',action='store_true'); modes.add_argument('--preflight',action='store_true'); modes.add_argument('--run',action='store_true')
    p.add_argument('--bench-qualified',action='store_true',help='Operator confirms independent stop, guard, 5%% duty/150 RPM envelope and effective current/voltage protection despite uncalibrated telemetry')
    p.add_argument('--target-rpm',type=int,choices=(60,80,100),default=80)
    p.add_argument('--hold',action='store_true',help='Screen for stable speed if achieved within existing bounded drive time; not PID control')
    p.add_argument('--orientation-deg',type=float,choices=(0,30,60,90),help='Operator-reported fixture orientation, not an IMU measurement')
    p.add_argument('--output',type=Path,default=Path('results'))
    args=p.parse_args()
    if args.self_test: return self_test()
    if not (args.run or args.preflight):
        print('PLAN ONLY: no serial access. 3->4->5% max, <=2.5s drive, target release',args.target_rpm,'RPM; speed trip 150 RPM. --self-test for offline validation.'); return 0
    if args.run and (not args.bench_qualified or args.orientation_deg is None): p.error('--run requires --bench-qualified and --orientation-deg; qualification must be real, not just a flag')
    if importlib.metadata.version('basicmicro')!='2.0.10': p.error('expected BasicMicro SDK 2.0.10')
    from basicmicro import Basicmicro
    root=args.output/('motor_commissioning_'+dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'_'+uuid.uuid4().hex[:8])
    j=Journal(root); rc=None; run=None; m={}
    def interrupt(signum,frame): raise KeyboardInterrupt(f'signal {signum}')
    signal.signal(signal.SIGTERM,interrupt)
    try:
        rc=Basicmicro(PORT,38400,timeout=.01,retries=2)
        if not rc.Open(): raise Fault('could not open controller')
        run=Run(rc,j,target=args.target_rpm,hold=args.hold)
        j.log('start',mode='live' if args.run else 'stationary',orientation_deg=args.orientation_deg,bench_qualified=args.bench_qualified,utc=dt.datetime.now(dt.timezone.utc).isoformat())
        m=run.execute(args.run)
    except BaseException as e:
        m={'outcome':'fault','reason':repr(e),'final_idle_verified':False}; j.log('outer_fault',error=repr(e))
    finally:
        if rc is not None:
            try: rc.close()
            except Exception as e: j.log('close_failure',error=repr(e)); m['close_error']=repr(e)
        m.update({'operator_orientation_deg':args.orientation_deg,'operator_bench_qualified':args.bench_qualified,'sdk':'2.0.10','port':PORT,'address':ADDRESS,'raw_events':'events.jsonl','timestamp_semantics':'host monotonic transaction windows; not sensor sampling timestamps'})
        j.finish(m,run.rows if run else [])
    print(json.dumps(m,indent=2)); print('Results:',root)
    if m.get('outcome')=='terminal_reversal_review': print('TERMINAL REVERSAL RECORDED. Reported idle verified; operator review required before a new trial.',file=sys.stderr)
    if not m.get('final_idle_verified'): print('IDLE NOT VERIFIED. Use independent stop; do not rerun automatically.',file=sys.stderr)
    return 0 if m['outcome'] in ('complete','stationary_pass') and m.get('final_idle_verified') else 1

if __name__=='__main__': raise SystemExit(main())
