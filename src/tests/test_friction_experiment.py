"""Offline tests of the final experimental policy, not a motor model."""
import unittest
from experiment_scripts import motor_commissioning_v3 as motor
from experiment_scripts.friction_experiment import ExperimentRun
from experiment_scripts.combined_commissioning_v2 import configs
from src.tests.test_combined_commissioning import FakeTeensy


class CurrentController(motor.FakeController):
    def __init__(self, clock, current):
        super().__init__(clock, 'normal')
        self.current = current

    def __getattr__(self, name):
        read = super().__getattr__(name)
        def wrapper(address):
            result = read(address)
            if name == 'ReadCurrents' and self.pwm > 1:
                return True, self.current, 0
            return result
        return wrapper


class ExperimentTests(unittest.TestCase):
    def run_case(self, scenario='normal', current=None, duty=5, sensor='normal', live=True):
        c = motor.FakeClock()
        rc = motor.FakeController(c, scenario) if current is None else CurrentController(c,current)
        j = motor.MemoryJournal()
        r = ExperimentRun(rc,j,FakeTeensy(c,rc,sensor),configs(),orientation=0,target=100 if scenario=='pwm_mismatch' else 30,
                          duty_percent=duty,clock=c,sleep=c.sleep)
        return r.execute(live),rc,j,r

    def test_margin_warnings_and_fixed_duty(self):
        for ca in (-81,-89,160):
            with self.subTest(ca=ca):
                m,rc,j,r=self.run_case(current=ca)
                self.assertEqual(m['outcome'],'complete',m)
                self.assertTrue(m['final_idle_verified'])
                self.assertFalse(m['fault_latched'])
                self.assertGreater(m['commissioning_current_warning_frames'],0)
                self.assertEqual(set(x for x in rc.writes if x),{motor.raw_duty(5)})
                self.assertTrue(all(x==0 for x in rc.writes[rc.writes.index(0):]))
                self.assertLessEqual(r.release_time-r.drive_start,motor.MAX_DRIVE+.05)
                self.assertTrue(any(k=='commissioning_current_margin' for k,_ in j.events))
                with self.assertRaises(motor.Fault): r.write(1)

    def test_hard_current_limits(self):
        for ca in (-100,179):
            with self.subTest(ca=ca):
                m,rc,_,_=self.run_case(current=ca)
                self.assertEqual(m['outcome'],'fault');self.assertIn('electrical cutoff',m['reason'])
                self.assertTrue(m['fault_latched']);self.assertEqual(rc.writes[-1],0)

    def test_hard_faults_and_sensor_failure(self):
        for case in ('voltage','status','disconnect','overspeed','reverse','ack_failure','pwm_mismatch','slow_read','zero_failure'):
            with self.subTest(case=case):
                m,rc,_,_=self.run_case(scenario=case)
                self.assertEqual(m['outcome'],'fault',m);self.assertFalse(m['final_idle_verified'])
                self.assertEqual(rc.writes[-1],0)
        m,rc,_,_=self.run_case(sensor='disconnect')
        self.assertEqual(m['outcome'],'fault');self.assertEqual(rc.writes[-1],0)

    def test_stationary_and_no_breakaway(self):
        m,rc,_,_=self.run_case(live=False)
        self.assertEqual(m['outcome'],'stationary_pass');self.assertEqual(rc.writes,[])
        m,rc,_,_=self.run_case(scenario='stall',duty=3)
        self.assertEqual(m['outcome'],'no_breakaway');self.assertTrue(m['final_idle_verified'])
        self.assertEqual(set(x for x in rc.writes if x),{motor.raw_duty(3)})

    def test_actual_terminal_pattern_and_renewed_power(self):
        c=motor.FakeClock();rc=motor.FakeController(c,'normal');j=motor.MemoryJournal()
        r=ExperimentRun(rc,j,FakeTeensy(c,rc),configs(),orientation=0,clock=c,sleep=c.sleep)
        r.idle_qualified=r.release_latched=True
        row=dict(phase='COAST_CANDIDATE',delta_count=-1,reported_rpm=-15.06,rolling_rpm=8.18,
                 calculated_rpm=-3.,command_raw=0,reported_pwm=0,pwm_m2=0,current_raw_ca=0,current_m2_raw_ca=0,status_raw=motor.IDLE)
        r.check_reversal(row)
        self.assertTrue(r.settling_started);self.assertEqual(r.terminal_speed_warning_count,1)
        for _ in range(20):r.check_reversal(dict(row,phase='TERMINAL_SETTLING'))
        self.assertGreater(r.terminal_travel,2)
        with self.assertRaises(motor.Fault):r.check_reversal(dict(row,reported_pwm=10))
        self.assertEqual(rc.writes,[])

    def test_settling_hard_overspeed(self):
        from src.tests.test_speed_decoder import RawFrameController
        c=motor.FakeClock(); rc=RawFrameController(c,6000,1,26784);j=motor.MemoryJournal()
        r=ExperimentRun(rc,j,FakeTeensy(c,rc),configs(),orientation=0,clock=c,sleep=c.sleep)
        r.idle_qualified=r.release_latched=r.settling_started=True
        r.last=dict(encoder_raw=26786,encoder_time_s=-.00875,unwrapped_count=26786,frame_start_s=-.01)
        with self.assertRaisesRegex(motor.Fault,'speed cutoff'):r.frame('TERMINAL_SETTLING')

    def conflict_frame(self, raw=4294967193, direction=0, phase='TERMINAL_SETTLING',
                       qualified=True, pwm=0, count=33735, current=0, status=None):
        from src.tests.test_speed_decoder import RawFrameController
        c=motor.FakeClock(); rc=RawFrameController(c,raw,direction,count);j=motor.MemoryJournal()
        rc.did_drive=True
        rc.replies['ReadPWMs']=(True,pwm,0)
        rc.replies['ReadCurrents']=(True,current,0)
        if status is not None: rc.replies['ReadError']=(True,status)
        r=ExperimentRun(rc,j,FakeTeensy(c,rc),configs(),orientation=0,clock=c,sleep=c.sleep)
        r.idle_qualified=r.release_latched=r.settling_started=qualified
        r.last=dict(encoder_raw=33734,encoder_time_s=-.00975,unwrapped_count=33734,frame_start_s=-.01)
        return r,j,phase

    def test_recorded_idle_direction_conflict(self):
        r,j,phase=self.conflict_frame()
        row=r.frame(phase)
        self.assertEqual(row['speed_raw'],4294967193)
        self.assertEqual(row['speed_status_raw'],0)
        self.assertAlmostEqual(row['reported_rpm'],-3.09)
        self.assertEqual(row['delta_count'],1)
        self.assertGreater(row['calculated_rpm'],0)
        self.assertEqual(r.speed_direction_conflict_count,1)
        self.assertTrue(r.combined[-1]['accepted'])
        self.assertFalse(r.stationary(row))
        self.assertTrue(any(k=='idle_speed_direction_conflict' for k,_ in j.events))

    def test_idle_conflict_does_not_mask_protections(self):
        for kwargs in ({'phase':'DRIVE'}, {'qualified':False}, {'pwm':1},
                       {'current':6}, {'status':motor.ACTIVE}, {'direction':2}):
            with self.subTest(kwargs=kwargs):
                r,_,phase=self.conflict_frame(**kwargs)
                with self.assertRaises(motor.Fault): r.frame(phase)
        for kwargs in ({'raw':2**32-6000}, {'count':33834}):
            with self.subTest(kwargs=kwargs):
                r,_,phase=self.conflict_frame(**kwargs)
                with self.assertRaisesRegex(motor.Fault,'speed cutoff'): r.frame(phase)

    def test_idle_conflict_then_complete_observation(self):
        # Inject an observed-format reply only after idle has already been
        # qualified and the stationary/settling state has been entered.
        c=motor.FakeClock(); rc=motor.FakeController(c,'normal');j=motor.MemoryJournal()
        r=ExperimentRun(rc,j,FakeTeensy(c,rc),configs(),orientation=0,target=30,
                        duty_percent=5,clock=c,sleep=c.sleep)
        original=rc.__getattr__('ReadSpeedM1'); injected=[]
        def speed(a):
            reply=original(a)
            if r.idle_qualified and r.settling_started and rc.cmd==0 and rc.pwm==0 and not injected:
                injected.append(True); return True,4294967193,0
            return reply
        rc.ReadSpeedM1=speed
        m=r.execute(True)
        self.assertEqual(injected,[True]);self.assertEqual(m['outcome'],'complete',m)
        self.assertTrue(m['final_idle_verified']);self.assertFalse(m['fault_latched'])
        self.assertEqual(m['idle_speed_direction_conflict_frames'],1)
        self.assertTrue(all(x==0 for x in rc.writes[rc.writes.index(0):]))
        self.assertGreaterEqual(m['post_standstill_complete_time_s']-m['reported_standstill_confirmed_time_s'],1.99)

if __name__=='__main__': unittest.main()
