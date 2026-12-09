"""Offline integration tests: no serial device or physical motion."""
import csv
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from experiment_scripts import motor_commissioning_v2 as v2
from experiment_scripts.combined_commissioning import CombinedRun, configs, check_envelope, export_combined, analyze_rows
from src.teensy_interface import SensorFrame

class FakeTeensy:
    def __init__(self, clock, controller, scenario='normal'):
        self.clock=clock; self.rc=controller; self.scenario=scenario; self.seq=0; self.calls=0
    def read_sample(self):
        self.calls+=1; start=round(self.clock()*1e9)
        active=self.rc.did_drive
        self.clock.sleep(.005 if not(active and self.scenario=='slow') else .060)
        end=round(self.clock()*1e9)
        if active and self.scenario=='disconnect': raise RuntimeError('mock sensor disconnected')
        self.seq=(self.seq+(2 if active and self.scenario=='gap' else 1))%2**32
        accel=(150,-158,-16440) if self.scenario!='wrong_angle' else (16400,0,0)
        return SensorFrame(self.seq,round(self.clock()*1e6)%2**32,not(active and self.scenario=='invalid_imu'),
                           (0,0,0),accel,(0 if active and self.scenario=='adc_rail' else 2048,-1,-1,-1,-1),start,end)

class Checks(unittest.TestCase):
    def run_case(self, sensor='normal', motor='normal', live=True):
        cfg=configs(); c=v2.FakeClock(); rc=v2.FakeController(c,motor); j=v2.MemoryJournal()
        teensy=FakeTeensy(c,rc,sensor)
        run=CombinedRun(rc,j,teensy,cfg,orientation=0,target=30,clock=c,sleep=c.sleep)
        m=run.execute(live)
        return m,rc,j,run,teensy
    def test_stationary(self):
        m,rc,j,r,t=self.run_case(live=False)
        self.assertEqual(m['outcome'],'stationary_pass',m); self.assertEqual(rc.writes,[])
        self.assertEqual(len(r.rows),len(r.combined)); self.assertTrue(all(x['accepted'] for x in r.combined))
        self.assertEqual(r.orientation_screen['matched_nominal_angle_deg'],0)
        self.assertEqual(r.combined[1]['motor']['encoder_delta_counts'],0)
        self.assertIsNotNone(r.combined[-1]['thermistor']['temperature_c'])
        self.assertGreater(r.combined[-1]['timing']['host_midpoint_skew_ms'],0)
    def test_normal_and_export(self):
        m,rc,j,r,t=self.run_case()
        self.assertEqual(m['outcome'],'complete',m); self.assertTrue(m['final_idle_verified'])
        self.assertTrue(any(x['phase']=='DRIVE' and x['accepted'] for x in r.combined))
        self.assertTrue(any(x['phase']=='COAST_CANDIDATE' and x['accepted'] for x in r.combined))
        self.assertEqual(rc.writes[-1],0)
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'combined.csv'; export_combined(r.combined,r.rows,path)
            with path.open() as f: rows=list(csv.DictReader(f))
            self.assertEqual(len(rows),len(r.combined)); self.assertIn('accel_raw_x',rows[0]); self.assertIn('temperature_c',rows[0])
            report=analyze_rows(rows,m,configs(),Path(d))
            self.assertFalse(report['accepted_scientific_trial'])
    def test_sensor_faults_latch(self):
        for scenario in ('disconnect','gap','invalid_imu','adc_rail','slow'):
            with self.subTest(scenario=scenario):
                m,rc,j,r,t=self.run_case(sensor=scenario)
                self.assertEqual(m['outcome'],'fault',m); self.assertTrue(rc.did_drive); self.assertEqual(rc.writes[-1],0)
                self.assertTrue(m['fault_zero_ack']); self.assertFalse(m['final_idle_verified'])
                self.assertFalse(r.combined[-1]['accepted']); self.assertIsNotNone(r.combined[-1]['error'])
                if scenario=='invalid_imu': self.assertIsNotNone(r.combined[-1]['thermistor'])
                if scenario=='adc_rail': self.assertIsNotNone(r.combined[-1]['imu'])
    def test_motor_fault_precedes_sensor_request(self):
        m,rc,j,r,t=self.run_case(motor='current')
        self.assertEqual(m['outcome'],'fault'); self.assertEqual(rc.writes[-1],0)
        self.assertIsNotNone(r.combined[-1]['motor_raw']); self.assertIsNone(r.combined[-1]['teensy_raw'])
        self.assertEqual(t.calls,len(r.combined)-1)
    def test_wrong_orientation_prevents_commands(self):
        m,rc,j,r,t=self.run_case(sensor='wrong_angle')
        self.assertEqual(m['outcome'],'fault'); self.assertEqual(rc.writes,[])
    def test_envelope_drift(self):
        cfg=configs(); check_envelope(cfg)
        cfg=deepcopy(cfg); cfg['hardware']['safety']['regen_current_limit_a']=.8
        with self.assertRaises(ValueError): check_envelope(cfg)

if __name__=='__main__': unittest.main()
