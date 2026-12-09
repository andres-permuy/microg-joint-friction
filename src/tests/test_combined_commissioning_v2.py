"""Phase 9B offline tests. No hardware or serial ports are opened."""
from copy import deepcopy
import tempfile
from pathlib import Path
import csv
import unittest
from experiment_scripts import motor_commissioning_v3 as v3
from experiment_scripts.combined_commissioning_v2 import CombinedRun, configs, check_envelope, export_combined, analyze_rows
from src.tests.test_combined_commissioning import FakeTeensy

class ReleaseController(v3.FakeController):
    """Inject one early trip on ramp-down, then optionally a second fault."""
    def __init__(self,c,scenario):
        super().__init__(c,'normal'); self.case=scenario; self.tripped=False; self.trip_write_index=None
    def __getattr__(self,name):
        read=super().__getattr__(name)
        def wrapper(a):
            value=read(a)
            if name=='ReadCurrents' and self.did_drive:
                if not self.tripped and (self.case=='drive_trip' or (self.cmd==0 and self.pwm>1)):
                    self.tripped=True; self.trip_write_index=len(self.writes)
                    return True,-80,0
                if self.tripped and self.case=='hard_after': return True,-100,0
                if self.tripped and self.case=='early_persistent' and self.pwm>1: return True,-85,0
            if name=='ReadMainBatteryVoltage' and self.tripped and len(self.writes)>self.trip_write_index and self.case=='voltage_after': return True,245
            if name=='ReadError' and self.tripped and len(self.writes)>self.trip_write_index and self.case=='disconnect_after': raise OSError('mock link loss after early trip')
            return value
        return wrapper
    def DutyM1(self,a,d):
        if self.tripped and self.case=='failed_zero' and d==0:
            self.writes.append(d); return False
        return super().DutyM1(a,d)

class Checks(unittest.TestCase):
    def run_case(self,motor='normal',sensor='normal',live=True,release=False):
        cfg=configs(); c=v3.FakeClock()
        rc=ReleaseController(c,motor) if release else v3.FakeController(c,motor)
        j=v3.MemoryJournal(); teensy=FakeTeensy(c,rc,sensor)
        run=CombinedRun(rc,j,teensy,cfg,orientation=0,target=30,clock=c,sleep=c.sleep)
        m=run.execute(live)
        return m,rc,j,run,teensy
    def test_stationary_and_envelope(self):
        m,rc,_,r,_=self.run_case(live=False)
        self.assertEqual(m['outcome'],'stationary_pass'); self.assertEqual(rc.writes,[])
        self.assertTrue(all(x['accepted'] for x in r.combined))
        cfg=configs(); check_envelope(cfg); cfg=deepcopy(cfg); cfg['hardware']['safety']['regen_current_limit_a']=1.2
        with self.assertRaises(ValueError): check_envelope(cfg)
    def test_normal_post_stop(self):
        m,rc,j,r,_=self.run_case()
        self.assertEqual(m['outcome'],'complete',m); self.assertTrue(m['final_idle_verified'])
        self.assertGreaterEqual(m['post_standstill_complete_time_s']-m['reported_standstill_confirmed_time_s'],1.99)
        self.assertGreaterEqual(sum(x['phase']=='POST_STANDSTILL' for x in r.rows),190)
        self.assertTrue(all(x==0 for x in rc.writes[rc.writes.index(0):]))
        self.assertLessEqual(r.release_time-r.drive_start,v3.MAX_DRIVE+.05)
        with self.assertRaises(v3.Fault): r.write(1)
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'combined.csv'; export_combined(r.combined,r.rows,path)
            with path.open() as f: rows=list(csv.DictReader(f))
            report=analyze_rows(rows,m,configs(),Path(d)); self.assertFalse(report['accepted_scientific_trial'])
    def test_early_release_trip_observe(self):
        for case in ('release_trip','drive_trip','early_persistent'):
            with self.subTest(case=case):
                m,rc,j,r,t=self.run_case(motor=case,release=True)
                self.assertEqual(m['outcome'],'fault',m); self.assertTrue(m['fault_latched']); self.assertTrue(m['fault_zero_ack'])
                self.assertTrue(m['final_idle_verified'],m); self.assertIsNone(m['fault_observation_error'])
                self.assertGreater(m['fault_observation_frames'],290)
                self.assertEqual(rc.writes[rc.trip_write_index:],[0])
                self.assertIsNotNone(m['early_current_event'])
                rejected=[x for x in r.combined if not x['accepted']]; self.assertEqual(len(rejected),1)
                self.assertIsNone(rejected[0]['teensy_raw']); self.assertTrue(any(x['phase']=='FAULT_OBSERVE' and x['accepted'] for x in r.combined))
                self.assertFalse(any(x['phase']=='FAULT_OBSERVE' for x in r.coast))
                if case=='early_persistent': self.assertGreater(m['early_current_observations'],0)
                with self.assertRaises(v3.Fault): r.write(1)
    def test_hard_fault_after_early_trip(self):
        for case in ('hard_after','voltage_after','disconnect_after','failed_zero'):
            with self.subTest(case=case):
                m,rc,j,r,_=self.run_case(motor=case,release=True)
                self.assertEqual(m['outcome'],'fault'); self.assertFalse(m['final_idle_verified'])
                self.assertEqual(rc.writes[rc.trip_write_index:],[0])
                if case=='failed_zero': self.assertFalse(m['fault_zero_ack']); self.assertEqual(m['fault_observation_frames'],0)
                else: self.assertTrue(m['fault_zero_ack']); self.assertIsNotNone(m['fault_observation_error'])
    def test_existing_faults(self):
        for case in ('voltage','status','disconnect','overspeed','reverse','ack_failure','pwm_mismatch','slow_read','zero_failure'):
            with self.subTest(case=case):
                m,rc,_,r,_=self.run_case(motor=case)
                self.assertEqual(m['outcome'],'fault',m); self.assertFalse(m['final_idle_verified']); self.assertEqual(rc.writes[-1],0)
                self.assertEqual(m['fault_observation_frames'],0)
        for sensor in ('disconnect','gap','invalid_imu','adc_rail','slow','wrong_angle'):
            with self.subTest(sensor=sensor):
                m,rc,_,r,_=self.run_case(sensor=sensor)
                self.assertEqual(m['outcome'],'fault'); self.assertFalse(m['final_idle_verified'])
                if sensor=='wrong_angle': self.assertEqual(rc.writes,[])
                else: self.assertEqual(rc.writes[-1],0)
    def scripted(self,scenario):
        c=v3.FakeClock(); rc=v3.FakeController(c,'normal'); j=v3.MemoryJournal(); r=v3.Run(rc,j,clock=c,sleep=c.sleep)
        r.release_latched=True
        # All times synthetic; a >2 count reverse movement, then standstill.
        base=dict(phase='RELEASE',delta_count=1,reported_rpm=12.,rolling_rpm=6.,calculated_rpm=3.,command_raw=0,
                  reported_pwm=0,pwm_m2=0,current_raw_ca=0,current_m2_raw_ca=0,status_raw=v3.IDLE)
        def frame(phase):
            c.sleep(.01); i=len(r.rows); row=dict(base,phase=phase,time_s=c())
            if i>=25: row.update(delta_count=-1,reported_rpm=-10.,rolling_rpm=-3.,calculated_rpm=-3.)
            if i>=40 and scenario!='never_stops': row.update(delta_count=0,reported_rpm=0.,rolling_rpm=0.,calculated_rpm=0.)
            if i==30 and scenario=='renewed_pwm': row['reported_pwm']=10
            if i==30 and scenario=='fast_reverse': row['reported_rpm']=-20.
            if i==30 and scenario=='renewed_current': row['current_raw_ca']=6
            if i==200 and scenario=='post_stop_motion': row.update(delta_count=1,reported_rpm=3.,rolling_rpm=3.,calculated_rpm=3.)
            if scenario=='never_idle': row.update(reported_pwm=10,status_raw=v3.ACTIVE)
            r.rows.append(row); r.last=row; r.check_reversal(row); return row
        r.frame=frame
        return c,rc,j,r
    def test_settling_and_post_stop_restart(self):
        for case in ('settles','post_stop_motion'):
            c,rc,j,r=self.scripted(case); r.observe_stop()
            self.assertTrue(r.final_idle); self.assertGreater(r.terminal_travel,2)
            self.assertIsNotNone(r.terminal_reversal); self.assertFalse(any(x['delta_count']<0 for x in r.coast))
            self.assertTrue(all(x==0 for x in rc.writes))
            if case=='post_stop_motion': self.assertTrue(any(k=='reported_standstill_interrupted' for k,_ in j.events))
    def test_settling_faults_and_deadlines(self):
        for case in ('renewed_pwm','fast_reverse','renewed_current','never_stops','never_idle'):
            with self.subTest(case=case):
                c,rc,j,r=self.scripted(case)
                with self.assertRaises(v3.Fault): r.observe_stop()
                self.assertFalse(r.final_idle); self.assertTrue(all(x==0 for x in rc.writes)); self.assertLessEqual(c(),15.02)
                if case=='never_idle': self.assertLess(c(),1.05)
    def test_powered_reverse_stays_fault(self):
        _,_,_,r=self.scripted('settles')
        with self.assertRaises(v3.Fault): r.check_reversal(dict(phase='DRIVE',delta_count=-1,reported_rpm=-10.,rolling_rpm=-3.,calculated_rpm=-3.))

if __name__=='__main__': unittest.main()
