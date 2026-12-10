"""Offline guards and lifecycle for expanded duty/speed; not a physical model."""
import json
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
