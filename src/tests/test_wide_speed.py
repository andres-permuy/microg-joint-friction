"""Offline guards and lifecycle for expanded duty/speed; not a physical model."""
import json
import gc
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from experiment_scripts import motor_commissioning_v3 as motor
from experiment_scripts.research_trial import ResearchRun, validate_plan, load_plan
from experiment_scripts.research_campaign import save, run_campaign, schedule
from experiment_scripts.combined_commissioning_v2 import configs
from src.tests.test_combined_commissioning import FakeTeensy
from src.tests.test_research_matrix import fixture

def wide_fixture():
    p=fixture('plateau',1600,12,2000,50)
    p.update(profile='wide-speed-1',pause_s=2)
    p['points'][0]['duty_percent']=60
    p['envelope'].update(max_duty_percent=60,min_pwm_ramp_up_pp_s=18,min_pwm_ramp_down_pp_s=18,max_release_observation_s=45,ramp_reference='mock ramp only')
    return p

class WideSpeedTests(unittest.TestCase):
    def test_staged_fault_is_archived_before_return(self):
        import hashlib
        import io
        from experiment_scripts import research_campaign as campaign
        class StoppedChild:
            def __init__(self, cmd, **kwargs):
                self.stdout = io.StringIO('FAULT: mock\n')
                path = Path(cmd[cmd.index('--output')+1])/'combined_commissioning_mock'
                path.mkdir()
                (path/'events.jsonl').write_bytes(b'fault evidence\n')
            def wait(self):
                return 1
            def poll(self):
                return 1
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spool = root/'ram'
            spool.mkdir()
            with patch.object(campaign.subprocess, 'Popen', StoppedChild), patch.object(campaign.tempfile, 'mkdtemp', return_value=str(spool)):
                with self.assertRaisesRegex(RuntimeError, 'No retry'):
                    campaign.launch(root,wide_fixture(),0,{'id':'test'},1,stage_in_ram=True)
            dest = root/'angle_00_test_01'
            name = 'combined_commissioning_mock/events.jsonl'
            raw = (dest/name).read_bytes()
            self.assertEqual(raw,b'fault evidence\n')
            self.assertEqual(json.loads((dest/'archive_sha256.json').read_text())[name],hashlib.sha256(raw).hexdigest())
            self.assertFalse(spool.exists())
            self.assertEqual(json.loads((dest/'recording_storage.json').read_text())['temporary_directory'],str(spool))

    def test_staged_archive_failure_preserves_ram_copy(self):
        from experiment_scripts.research_campaign import archive_staged_trial
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spool, destination = root/'ram',root/'disk'
            spool.mkdir()
            destination.mkdir()
            for path, value in ((spool,b'new'), (destination,b'old')):
                (path/'events.jsonl').write_bytes(value)
            with self.assertRaises(FileExistsError):
                archive_staged_trial(spool,destination)
            self.assertEqual((spool/'events.jsonl').read_bytes(),b'new')
            self.assertEqual((destination/'events.jsonl').read_bytes(),b'old')

    def test_slow_intent_journal_prevents_stale_drive(self):
        clock = motor.FakeClock()
        class SlowJournal(motor.MemoryJournal):
            def log(self, kind, **data):
                super().log(kind, **data)
                if kind == 'command_intent' and data['raw']:
                    clock.sleep(.06)
        p = wide_fixture()
        rc = motor.FakeController(clock, 'normal')
        run = ResearchRun(rc, SlowJournal(), FakeTeensy(clock, rc), configs(), orientation=0,
                          target=1600, duty_percent=60, clock=clock, sleep=clock.sleep,
                          plan=p, point=p['points'][0])
        result = run.execute(True)
        self.assertIn('Stale telemetry after logging nonzero intent', result['reason'])
        self.assertTrue(result['fault_zero_ack'])
        self.assertEqual(rc.writes, [0])

    def test_bounded_gc_policy_restores_on_exception(self):
        from experiment_scripts.friction_experiment import ExperimentRun
        plan = dict(wide_fixture(), profile='release-rate-1', release_accel_raw_s=32768,
                    supply_description='offline fixture', capture_timing_policy='defer-cyclic-gc-v1')
        with self.assertRaises(ValueError):
            validate_plan(dict(plan, capture_timing_policy='unknown'))
        clock = motor.FakeClock()
        rc = motor.FakeController(clock, 'normal')
        run = ResearchRun(rc, motor.MemoryJournal(), FakeTeensy(clock, rc), configs(), orientation=0,
                          target=1600, duty_percent=60, clock=clock, sleep=clock.sleep,
                          plan=plan, point=plan['points'][0])
        enabled = gc.isenabled()
        try:
            for before in (True, False):
                (gc.enable if before else gc.disable)()
                def interrupted(live):
                    self.assertFalse(gc.isenabled())
                    raise OSError('simulated interruption')
                with patch.object(ExperimentRun, 'execute', side_effect=interrupted):
                    with self.assertRaises(OSError):
                        run.execute(True)
                self.assertEqual(gc.isenabled(), before)
        finally:
            (gc.enable if enabled else gc.disable)()

    def test_per_point_speed_cutoff(self):
        p = dict(wide_fixture(), profile='release-rate-1', release_accel_raw_s=32768,
                 supply_description='offline fixture')
        point = p['points'][0]
        for invalid in (None, 1700, 2001):
            point['max_speed_rpm'] = invalid
            with self.assertRaises(ValueError):
                validate_plan(p, live=True)
        point['max_speed_rpm'] = 1800
        clock = motor.FakeClock()
        rc = motor.FakeController(clock, 'normal')
        run = ResearchRun(rc, motor.MemoryJournal(), FakeTeensy(clock, rc), configs(),
                          orientation=0, target=1600, duty_percent=60, clock=clock,
                          sleep=clock.sleep, plan=p, point=point)
        self.assertEqual(run.speed_limit_rpm, 1800)

    def test_release_rate_plan_is_separate_and_unqualified(self):
        plan = load_plan('experiment_scripts/plans/release_rate_pilot_candidate.json')
        self.assertEqual(len(schedule(plan, [])), 1)
        with self.assertRaises(ValueError):
            validate_plan(plan, live=True)
        for rate in (None, True, 0, -1, 1.5, 655360):
            with self.subTest(rate=rate), self.assertRaises(ValueError):
                validate_plan(dict(plan, release_accel_raw_s=rate))
        with self.assertRaises(ValueError):
            validate_plan(dict(plan, profile='wide-speed-1'))

    def test_release_rate_zero_refresh_and_failure_latch(self):
        class ReleaseController(motor.FakeController):
            def GetDefaultAccels(self, address):
                return (True, 6553, 6553, 655360, 655360)

            def DutyAccelM1(self, address, accel, duty):
                self.release_packets.append((address, accel, duty))
                if self.scenario == 'release_nack':
                    return False
                return super().DutyM1(address, duty)

            def ReadCurrents(self, address):
                if self.scenario == 'release_current' and self.release_packets:
                    return (True, -182, 0)
                return super().__getattr__('ReadCurrents')(address)

        plan = dict(wide_fixture(), profile='release-rate-1', release_accel_raw_s=32768,
                    supply_description='offline fixture')
        plan['capture_timing_policy'] = 'defer-cyclic-gc-v1'
        for scenario in ('normal', 'release_nack', 'release_current'):
            with self.subTest(scenario=scenario):
                clock = motor.FakeClock()
                rc = ReleaseController(clock, scenario)
                rc.release_packets = []
                run = ResearchRun(rc, motor.MemoryJournal(), FakeTeensy(clock, rc), configs(),
                                  orientation=0, target=1600, duty_percent=60, clock=clock,
                                  sleep=clock.sleep, plan=plan, point=plan['points'][0])
                result = run.execute(True)
                self.assertEqual(result['gc_enabled_after_capture'], result['gc_enabled_before_capture'])
                self.assertEqual(result['capture_timing_policy'], plan['capture_timing_policy'])
                self.assertTrue(rc.release_packets)
                self.assertEqual(set(rc.release_packets), {(128, 32768, 0)})
                self.assertTrue(all(duty == 0 for duty in rc.writes[rc.writes.index(0):]))
                if scenario == 'normal':
                    self.assertGreater(len(rc.release_packets), 1)
                    self.assertTrue(result['final_idle_verified'])
                else:
                    self.assertEqual(len(rc.release_packets), 1)
                    self.assertTrue(result['fault_zero_ack'])
                    self.assertFalse(result['final_idle_verified'])
                    reason = 'command failed' if scenario == 'release_nack' else '-1.82 A'
                    self.assertIn(reason, result['reason'])

    def test_candidate_plan_is_not_live(self):
        p=load_plan(Path('experiment_scripts/plans/research_wide_speed.json'))
        self.assertEqual(len(schedule(p,[])),48)
        with self.assertRaises(ValueError):validate_plan(p,True)
        p=wide_fixture();validate_plan(p,True)
        p['envelope']['max_duty_percent']=59
        with self.assertRaisesRegex(ValueError,'qualified duty'):validate_plan(p,True)
    def test_ramp_evidence_and_headroom(self):
        for key,value in [('ramp_reference',''),('min_pwm_ramp_up_pp_s',None),('max_release_observation_s',None),('max_speed_rpm',1700),('min_pwm_ramp_down_pp_s',1)]:
            p=wide_fixture();p['envelope'][key]=value
            with self.subTest(key=key), self.assertRaises(ValueError):validate_plan(p,True)
    def run_mock(self,scenario='normal',controller=motor.FakeController):
        p=wide_fixture();clock=motor.FakeClock();rc=controller(clock,scenario);j=motor.MemoryJournal()
        r=ResearchRun(rc,j,FakeTeensy(clock,rc),configs(),orientation=0,target=1600,duty_percent=60,clock=clock,sleep=clock.sleep,plan=p,point=p['points'][0]);return r.execute(True),rc,r
    def test_high_duty_ramp_and_stop(self):
        m,rc,r=self.run_mock()
        self.assertEqual(m['outcome'],'complete',m['reason']);self.assertTrue(m['final_idle_verified']);self.assertEqual(m['reason'],'plateau_complete');self.assertGreater(m['peak_abs_reported_rpm'],1000);self.assertEqual(m['max_duty_percent'],60);self.assertEqual(m['speed_trip_rpm'],2000);self.assertGreater(m['electrical_release_deadline_s'],3);self.assertTrue(m['duty_summary']);self.assertEqual(rc.writes[-1],0)
        self.assertTrue(all(x==0 for x in rc.writes[rc.writes.index(0):]));self.assertEqual(r.plateau_result['state'],'complete');self.assertEqual(m['plateau_speed_policy'],'encoder-displacement-1000ms-v1')
    def test_stuck_release(self):
        class Stuck(motor.FakeController):
            def advance(self):
                if self.did_drive and self.cmd==0:
                    self.cmd=motor.raw_duty(60)
                    try: super().advance()
                    finally: self.cmd=0
                else: super().advance()
        m,rc,_=self.run_mock(controller=Stuck)
        self.assertTrue(m['fault_latched']);self.assertIn('release ramp',m['reason']);self.assertEqual(rc.writes[-1],0)
    def test_hardware_guards_still_apply(self):
        for scenario in ('voltage','status','disconnect'):
            m,rc,_=self.run_mock(scenario)
            self.assertTrue(m['fault_latched'],scenario);self.assertEqual(rc.writes[-1],0)
    def test_checkpoints_and_aggregate(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            with patch('experiment_scripts.research_campaign.summaries',return_value=([],[],[])) as summary:
                save(root,wide_fixture(),[],[],'running');self.assertTrue((root/'campaign.json').exists());summary.assert_not_called()
                save(root,wide_fixture(),[],[],'complete');summary.assert_called_once()
    def test_pause_only_between_trials_same_orientation(self):
        p=fixture();p['orientations']=[0,90];p['points'][0]['trials']=2
        base=dict(point_id='point',orientation_verified_both=True,baseline_present=False,stribeck_present=False,stribeck_preferred=False,plateau_complete=False,coulomb_mNm=None,viscous_mNm_s_rad=None,speed_min_rpm=None,speed_max_rpm=None,coast_duration_s=.2,coast_temp_c=25.,config_sha256='same')
        pauses=[];answers=iter(['READY 0','READY 90'])
        with tempfile.TemporaryDirectory() as d:
            rows=[];attempts=[]
            run_campaign(Path(d),p,rows,attempts,launcher=lambda root,plan,angle,pt,i:dict(base,orientation_deg=angle,source_sha256=f'{angle}-{i}'),ask=lambda _:next(answers),sleep=pauses.append)
            self.assertEqual(pauses,[5,5]);self.assertEqual(len(rows),4)
    def test_deferred_fit_and_checkpoint_reanalysis(self):
        from experiment_scripts.combined_commissioning_v2 import offline_analysis,export_combined
        from experiment_scripts.research_campaign import summarize_trial
        from experiment_scripts.research_fit_campaign import fit_campaign
        from experiment_scripts.research_trial import digest
        p=fixture();c=motor.FakeClock();rc=motor.FakeController(c,'normal');j=motor.MemoryJournal();point=p['points'][0]
        r=ResearchRun(rc,j,FakeTeensy(c,rc),configs(),orientation=0,target=point['target_rpm'],duty_percent=point['duty_percent'],clock=c,sleep=c.sleep,plan=p,point=point)
        m=r.execute(True);self.assertTrue(m['final_idle_verified']);m.update(operator_orientation_deg=0,combined_attempts=len(r.combined),combined_accepted=len(r.combined),combined_errors=[],source_configs=configs())
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);checkpoint=root/'research_campaign_mock';capture=checkpoint/'angle_00_point_01'/'combined_commissioning_mock';capture.mkdir(parents=True)
            export_combined(r.combined,r.rows,capture/'combined.csv');(capture/'manifest.json').write_text(json.dumps(m))
            with patch('experiment_scripts.combined_commissioning_v2.compare_models',side_effect=AssertionError('fit called during capture audit')):
                report=offline_analysis(capture,configs(),fit_models=False)
            self.assertTrue(report['model_fit_deferred']);self.assertIsNone(report['model']);self.assertIsInstance(report['prefix_samples'],int)
            row=summarize_trial(capture,p,0,point);self.assertTrue(row['model_fit_deferred']);self.assertTrue(row['orientation_verified_both'])
            # Simulate relocated archive path, not an accessible Pi path.
            row['directory']='/remote/pi/results/'+str(capture.relative_to(root));save(checkpoint,p,[row],[],'complete')
            old=(checkpoint/'campaign.json').read_bytes();raw=(capture/'combined.csv').read_bytes()
            out=fit_campaign(checkpoint,root/'offline')
            final=json.loads((out/'campaign.json').read_text())['trials'][0]
            self.assertFalse(final['model_fit_deferred']);self.assertEqual(final['source_sha256'],row['source_sha256']);self.assertEqual((checkpoint/'campaign.json').read_bytes(),old);self.assertEqual((capture/'combined.csv').read_bytes(),raw)
            with (capture/'combined.csv').open('a') as f:f.write('\n')
            with self.assertRaisesRegex(ValueError,'Capture hash mismatch'):fit_campaign(checkpoint,root/'offline')

    def test_wide_estimator_window_and_gap(self):
        from src.steady_state import WideEncoderPlateauSpeed, EncoderPlateauSpeed
        e=WideEncoderPlateauSpeed(2000)
        for i in range(100):
            self.assertIsNone(e.update(i/100, i*300))
        self.assertAlmostEqual(e.update(1.,30000),900.)
        self.assertIsNone(e.update(1.10,33000))
        self.assertEqual(EncoderPlateauSpeed.WINDOW_S,.25)

    def test_wide_live_offline_policy(self):
        from experiment_scripts.combined_commissioning_v2 import offline_analysis,export_combined
        m,rc,r=self.run_mock()
        self.assertTrue(m['final_idle_verified'])
        m.update(operator_orientation_deg=0,combined_attempts=len(r.combined),combined_accepted=len(r.combined),combined_errors=[],source_configs=configs())
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            export_combined(r.combined,r.rows,root/'combined.csv')
            (root/'manifest.json').write_text(json.dumps(m))
            report=offline_analysis(root,configs(),fit_models=False)
            self.assertEqual(report['plateau_speed_policy'],m['plateau_speed_policy'])
            self.assertEqual(report['plateau']['state'],'complete')
            self.assertAlmostEqual(report['plateau']['mean_rpm'],m['live_plateau']['mean_rpm'],places=8)
