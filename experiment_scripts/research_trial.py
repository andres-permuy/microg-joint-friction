#!/usr/bin/env python3
"""Research matrix single-trial entry. Qualification is supplied by the team,
not inferred from successful runs. Only the explicitly qualified negative
reported-current floor is configurable; defaults and hardware settings remain.
"""
import argparse
from collections import deque
from dataclasses import asdict
import hashlib
import json
import math
from pathlib import Path
from statistics import median
from experiment_scripts import motor_commissioning_v3 as motor
from experiment_scripts.friction_experiment import ExperimentRun
from experiment_scripts.combined_commissioning_v2 import main as combined_main
from src.steady_state import SteadyStateDetector, PlateauObservation, PlateauState, EncoderPlateauSpeed

ANGLES=(0,30,60,90)

def digest(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

def number(value,lo,hi,name):
    if type(value) not in (int,float) or not math.isfinite(value) or not lo<=value<=hi:
        raise ValueError(f'{name} must be in [{lo}, {hi}]')
    return value

def current_floor_ca(env, live=False):
    """Signed, uncalibrated reported current; not DC-bus regen current."""
    value=number(env.get('min_reported_current_a',motor.DEFAULT_MIN_CURRENT_CA/100),
                 motor.RESEARCH_MIN_CURRENT_CA/100,motor.DEFAULT_MIN_CURRENT_CA/100,
                 'min_reported_current_a')
    ca=round(value*100)
    if not math.isclose(value,ca/100,rel_tol=0,abs_tol=1e-9):
        raise ValueError('min_reported_current_a must use 0.01 A increments')
    if live and ca<motor.DEFAULT_MIN_CURRENT_CA and not (
        isinstance(env.get('current_limit_reference'),str) and env['current_limit_reference'].strip()):
        raise ValueError('Expanded reported-current floor requires current_limit_reference documenting the electrical review')
    return ca


def load_plan(path, live=False):
    plan=json.loads(Path(path).read_text()); validate_plan(plan,live); return plan

def validate_plan(plan,live=False):
    if plan.get('schema')!='research-matrix-1': raise ValueError('Unsupported matrix schema')
    angles=plan['orientations']; points=plan['points']; env=plan['envelope']
    current_floor_ca(env,live)
    if not angles or any(type(a) is not int or a not in ANGLES for a in angles) or len(set(angles))!=len(angles): raise ValueError('Invalid orientations')
    if not points: raise ValueError('No operating points')
    ids=set()
    for p in points:
        key=p['id']
        if not isinstance(key,str) or not key or not key.isascii() or not all(c.isalnum() or c in '_-' for c in key) or key in ids: raise ValueError('Invalid/duplicate point ID')
        ids.add(key)
        if p['mode'] not in ('coast','plateau') or type(p['duty_percent']) is not int or p['duty_percent'] not in (3,4,5): raise ValueError('Invalid point mode/duty')
        if type(p['target_rpm']) is not int: raise ValueError('Integer RPM required')
        number(p['target_rpm'],30,280,'target RPM')
        number(p['drive_s'],.5,12,'powered duration')
        if type(p['trials']) is not int or not 1<=p['trials']<=20: raise ValueError('Trials must be 1..20')
    number(plan['pause_s'],5,600,'pause')
    if type(plan['seed']) is not int: raise ValueError('Integer ordering seed required')
    # Bounds are software scope only; never an assembly rating. A qualified
    # envelope is explicit even for the demonstrated operating point.
    for key,lo,hi in [('max_speed_rpm',60,300),('max_drive_s',.5,12),('max_surface_temp_c',10,100)]:
        if env.get(key) is not None: number(env[key],lo,hi,key)
    if live:
        if not all(isinstance(env.get(k),str) and env[k].strip() for k in ('qualified_by','qualification_reference')): raise ValueError('Team qualification name and evidence reference required')
        if any(env.get(k) is None for k in ('max_speed_rpm','max_drive_s','max_surface_temp_c')): raise ValueError('Complete the team-qualified speed, time and surface-temperature envelope before powered execution')
        for p in points:
            if p['drive_s']>env['max_drive_s'] or p['target_rpm']>env['max_speed_rpm']-max(20,.1*env['max_speed_rpm']): raise ValueError('Point exceeds drive limit or lacks release headroom: '+p['id'])
    return plan

class ResearchRun(ExperimentRun):
    def __init__(self,*args,plan,point,**kwargs):
        validate_plan(plan,True)
        if point not in plan['points']: raise ValueError('Point not in approved matrix')
        super().__init__(*args,**kwargs)
        if self.duty_percent!=point['duty_percent'] or self.target!=point['target_rpm'] or self.orientation not in plan['orientations']: raise ValueError('Point differs from plan')
        self.plan,self.point=plan,point
        self.speed_limit_rpm=plan['envelope']['max_speed_rpm']
        self.min_current_ca=current_floor_ca(plan['envelope'],True)
        self.drive_cap=point['drive_s']
        self.temp_window=deque()
        self.detector=SteadyStateDetector(args[3]['control'] if len(args)>3 else kwargs['cfg']['control'])
        self.plateau_result=None
        self.plateau_speed=EncoderPlateauSpeed(motor.CPR)
    def frame(self,phase):
        r=super().frame(phase)
        temp=self.combined[-1]['thermistor']['temperature_c']
        t=r['time_s']; self.temp_window.append((t,temp))
        while self.temp_window and self.temp_window[0][0]<t-1: self.temp_window.popleft()
        # A surface-temperature limit is not a winding-temperature limit.
        # Suppress isolated ADC spikes with the trailing median, retain all raw data.
        if phase in ('PREFLIGHT','DRIVE') and len(self.temp_window)>=5 and median(x[1] for x in self.temp_window)>=self.plan['envelope']['max_surface_temp_c']:
            self.j.log('surface_temperature_limit',median_c=median(x[1] for x in self.temp_window),phase=phase)
            raise motor.Fault('surface temperature limit')
        return r
    def drive(self):
        base=self.last['unwrapped_count']; self.final_idle=False; self.drive_start=self.clock()
        duty=motor.raw_duty(self.duty_percent); self.write(duty)
        while self.clock()-self.drive_start<self.drive_cap:
            r=self.frame('DRIVE'); elapsed=self.clock()-self.drive_start; rpm=r['rolling_rpm'] or 0
            if self.breakaway is None and r['unwrapped_count']-base>=20 and rpm>=5:
                self.breakaway=dict(time_s=r['time_s'],command_raw=duty,reported_pwm=r['reported_pwm'],displacement_counts=r['unwrapped_count']-base,rolling_rpm=rpm)
                self.j.log('breakaway_screen',**self.breakaway)
            if elapsed>=.35 and abs(r['reported_pwm']-duty)>1: raise motor.Fault('applied PWM did not reach commanded step')
            if max(rpm,r['reported_rpm'])>=self.target: return 'target_release' if self.point['mode']=='coast' else 'plateau_speed_ceiling_release'
            if self.point['mode']=='plateau':
                plateau_rpm=self.plateau_speed.update(r['encoder_time_s'],r['unwrapped_count'])
                if plateau_rpm is None:
                    self.detector.reset()
                else:
                    state=self.detector.update(PlateauObservation(r['encoder_time_s'],plateau_rpm,duty,r['reported_pwm']))
                    self.plateau_result=asdict(state)
                    if state.state==PlateauState.COMPLETE:
                        self.plateau=self.plateau_result; return 'plateau_complete'
            if elapsed>=.5 and self.breakaway is None: return 'no_breakaway_fixed_duty'
            if elapsed>=.5 and rpm<5: return 'motion_lost_release'
            if elapsed>=self.drive_cap: break
            if self.clock()-self.last_write>=.10: self.write(duty)
        return 'drive_time_cap'
    def execute(self,live):
        m=super().execute(live)
        m.update(experiment_policy='research-matrix-1',research_plan_sha256=digest(self.plan),research_point=self.point,
                 research_envelope=self.plan['envelope'],research_plan=self.plan,max_drive_s=self.drive_cap,live_plateau=self.plateau_result,
                 plateau_speed_policy=EncoderPlateauSpeed.POLICY if self.point['mode']=='plateau' else 'legacy-rolling',
                 thermistor_attachment=self.plan.get('thermistor_attachment','unspecified'),
                 reported_current_policy='research-profile-floor-1',
                 current_limit_reference=self.plan['envelope'].get('current_limit_reference'),
                 current_limit_is_calibrated_armature_or_bus_measurement=False)
        return m

def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--plan',required=True,type=Path);p.add_argument('--point',required=True)
    p.add_argument('--orientation-deg',required=True,type=int,choices=ANGLES);p.add_argument('--output',type=Path,default=Path('results'))
    p.add_argument('--run',action='store_true');p.add_argument('--bench-qualified',action='store_true');p.add_argument('--encoder-qualified',action='store_true')
    a=p.parse_args()
    try:
        plan=load_plan(a.plan,a.run); point=next(x for x in plan['points'] if x['id']==a.point)
        if a.orientation_deg not in plan['orientations']: raise ValueError('Orientation outside plan')
    except (ValueError,KeyError,StopIteration,OSError) as e: p.error(str(e))
    if not a.run: print('PLAN ONLY:',json.dumps(point)); return 0
    if not (a.bench_qualified and a.encoder_qualified): p.error('Bench and encoder qualification required')
    argv=['--run','--bench-qualified','--encoder-qualified','--orientation-deg',str(a.orientation_deg),'--duty-percent',str(point['duty_percent']),'--target-rpm',str(point['target_rpm']),'--output',str(a.output)]
    return combined_main(ResearchRun,experiment=True,argv=argv,target_choices=(point['target_rpm'],),run_options=dict(plan=plan,point=point))

if __name__=='__main__': raise SystemExit(main())
