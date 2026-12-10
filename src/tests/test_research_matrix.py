"""Offline regression tests for research profiles, acquisition, and aggregation."""
from dataclasses import replace
import csv
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from experiment_scripts import motor_commissioning_v3 as motor
from experiment_scripts.combined_commissioning_v2 import configs,export_combined,offline_analysis
from experiment_scripts.research_trial import ResearchRun,validate_plan,digest
from src.steady_state import EncoderPlateauSpeed
from experiment_scripts.research_campaign import summarize_trial,schedule,regression,robust,summaries,run_campaign,add,nonlinear_curves,selected_schedule
from src.tests.test_combined_commissioning import FakeTeensy
from src.tests.test_friction_experiment import CurrentController


def fixture(mode='coast',target=30,drive=2.5,limit=150,temp=50):
    return {'schema':'research-matrix-1','orientations':[0], 'seed':1,'pause_s':5,
        'thermistor_attachment':'mock', 'envelope':{'qualified_by':'mock only','qualification_reference':'not physical','max_speed_rpm':limit,'max_drive_s':drive,'max_surface_temp_c':temp},
        'points':[{'id':'point','mode':mode,'duty_percent':5,'target_rpm':target,'drive_s':drive,'trials':2}]}

class ResearchTests(unittest.TestCase):
    def case(self,plan=None,scenario='normal',current=None,sensor='normal',live=True):
        p=plan or fixture();c=motor.FakeClock();rc=motor.FakeController(c,scenario) if current is None else CurrentController(c,current);j=motor.MemoryJournal();pt=p['points'][0]
        r=ResearchRun(rc,j,FakeTeensy(c,rc,sensor),configs(),orientation=0,target=pt['target_rpm'],duty_percent=pt['duty_percent'],clock=c,sleep=c.sleep,plan=p,point=pt)
        return r.execute(live),rc,r,j
    def test_profile_requires_evidence(self):
        p=fixture();p['envelope']['qualified_by']='';validate_plan(p)
        with self.assertRaises(ValueError):validate_plan(p,True)
        p=fixture(target=140)
        with self.assertRaisesRegex(ValueError,'headroom'):validate_plan(p,True)
        p=fixture();p['envelope']['max_drive_s']=1
        with self.assertRaisesRegex(ValueError,'drive limit'):validate_plan(p,True)
    def test_complete_and_manifest(self):
        m,rc,r,_=self.case();self.assertEqual(m['outcome'],'complete',m);self.assertTrue(m['final_idle_verified']);self.assertEqual(m['experiment_policy'],'research-matrix-1');self.assertEqual(m['research_plan_sha256'],digest(fixture()));self.assertEqual(m['speed_trip_rpm'],150)
        self.assertTrue(all(x==0 for x in rc.writes[rc.writes.index(0):]));self.assertTrue(r.combined[-1]['accepted'])
    def test_plateau_and_cap(self):
        p=fixture('plateau',100,8)
        m,rc,r,_=self.case(p);self.assertEqual(m['outcome'],'complete',m);self.assertEqual(m['reason'],'plateau_complete',m);self.assertEqual(m['live_plateau']['state'],'complete');self.assertLess(r.release_time-r.drive_start,8.05)
        p=fixture('plateau',100,1)
        m,rc,r,_=self.case(p);self.assertEqual(m['reason'],'drive_time_cap');self.assertLess(r.release_time-r.drive_start,1.05)
    def test_plateau_encoder_window_and_gap(self):
        speed=EncoderPlateauSpeed(2000)
        self.assertIsNone(speed.update(0.,0))
        self.assertIsNone(speed.update(.01,33))
        for i in range(2,25):
            self.assertIsNone(speed.update(i*.01,round(i*100/3)))
        self.assertAlmostEqual(speed.update(.25,833),99.96)
        self.assertIsNone(speed.update(.4,1333))
        self.assertIsNone(speed.update(.41,1367))

    def test_plateau_policy_replay(self):
        p=fixture('plateau',100,8)
        m,rc,r,_=self.case(p)
        self.assertEqual(m['plateau_speed_policy'],EncoderPlateauSpeed.POLICY)
        self.assertEqual(m['reason'],'plateau_complete')
        m.update(operator_orientation_deg=0,combined_attempts=len(r.combined),combined_accepted=len(r.combined),combined_errors=[],source_configs=configs())
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);export_combined(r.combined,r.rows,root/'combined.csv');(root/'manifest.json').write_text(json.dumps(m))
            report=offline_analysis(root,configs())
            self.assertEqual(report['plateau_speed_policy'],EncoderPlateauSpeed.POLICY)
            self.assertEqual(report['plateau']['state'],'complete')
            self.assertAlmostEqual(report['plateau']['mean_rpm'],m['live_plateau']['mean_rpm'])
            self.assertAlmostEqual(report['plateau']['measurement_end_s'],m['live_plateau']['measurement_end_s'])

    def test_hard_guards_unchanged(self):
        for ca in (-100,179):
            m,rc,_,_=self.case(current=ca);self.assertIn('electrical cutoff',m['reason']);self.assertEqual(rc.writes[-1],0)
        for scenario in ('overspeed','voltage','status','disconnect','reverse'):
            m,rc,_,_=self.case(scenario=scenario);self.assertTrue(m['fault_latched']);self.assertEqual(rc.writes[-1],0)
        m,rc,_,_=self.case(fixture(limit=180),scenario='overspeed');self.assertEqual(m['speed_trip_rpm'],180);self.assertIn('speed cutoff',m['reason'])
    def test_explicit_current_profile(self):
        p=fixture();p['envelope']['min_reported_current_a']=-1.78
        with self.assertRaisesRegex(ValueError,'current_limit_reference'):validate_plan(p,True)
        p['envelope']['current_limit_reference']='mock electrical review, not hardware approval'
        for value in (-15,-1.99,-1.79,-.98,-1.785,True,float('nan')):
            p['envelope']['min_reported_current_a']=value
            with self.assertRaises(ValueError):validate_plan(p,True)
        p['envelope']['min_reported_current_a']=-1.78
        for ca in (-126,-178,178):
            m,rc,r,j=self.case(p,current=ca)
            self.assertEqual(m['outcome'],'complete',m);self.assertTrue(m['final_idle_verified'])
            self.assertEqual(m['current_cutoffs_A'],[-1.78,1.78]);self.assertGreater(m['commissioning_current_warning_frames'],0)
            self.assertEqual(rc.writes[-1],0)
        for ca in (-179,179):
            m,rc,r,j=self.case(p,current=ca)
            self.assertTrue(m['fault_latched']);self.assertIn(f'{ca/100:.2f} A',m['reason']);self.assertEqual(rc.writes[-1],0)
            self.assertTrue(any(k=='electrical_cutoff' for k,d in j.events))
        m,rc,r,j=self.case(p,scenario='voltage')
        self.assertIn('bus voltage 24.5 V',m['reason']);self.assertEqual(rc.writes[-1],0)
        m,rc,r,j=self.case(p,scenario='status')
        self.assertIn('controller status',m['reason']);self.assertEqual(rc.writes[-1],0)
        m,rc,r,j=self.case(p,scenario='bad_config');self.assertTrue(m['fault_latched']);self.assertEqual(rc.writes,[])
        m,rc,r,j=self.case(p,sensor='disconnect');self.assertTrue(m['fault_latched']);self.assertEqual(rc.writes[-1],0)
    def test_current_profile_offline_provenance(self):
        p=fixture();p['envelope'].update(min_reported_current_a=-1.78,current_limit_reference='mock electrical review')
        m,rc,r,j=self.case(p,current=-126)
        m.update(operator_orientation_deg=0,combined_attempts=len(r.combined),combined_accepted=len(r.combined),combined_errors=[],source_configs=configs())
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);export_combined(r.combined,r.rows,root/'combined.csv');(root/'manifest.json').write_text(json.dumps(m))
            report=offline_analysis(root,configs());self.assertEqual(report['capture_current_cutoffs_A'],[-1.78,1.78]);self.assertFalse(report['accepted_scientific_trial'])
            self.assertEqual(configs()['hardware']['safety']['regen_current_limit_a'],.99)
    def test_thermal_and_orientation_preflight(self):
        m,rc,_,_=self.case(fixture(temp=20));self.assertIn('surface temperature',m['reason']);self.assertEqual(rc.writes,[])
        m,rc,_,_=self.case(sensor='wrong_angle');self.assertIn('orientation',m['reason']);self.assertEqual(rc.writes,[])
    def test_temperature_trip_during_drive(self):
        p=fixture('plateau',100,8,temp=35);c=motor.FakeClock();rc=motor.FakeController(c,'normal');j=motor.MemoryJournal()
        class WarmTeensy(FakeTeensy):
            def read_sample(self):
                s=super().read_sample()
                return replace(s,thermistor_adc=(1000,-1,-1,-1,-1)) if self.rc.did_drive else s
        r=ResearchRun(rc,j,WarmTeensy(c,rc),configs(),orientation=0,target=100,duty_percent=5,clock=c,sleep=c.sleep,plan=p,point=p['points'][0])
        m=r.execute(True);self.assertTrue(rc.did_drive);self.assertIn('surface temperature',m['reason']);self.assertTrue(m['fault_zero_ack']);self.assertEqual(rc.writes[-1],0)
    def test_export_and_thermal_summary(self):
        p=fixture();m,rc,r,_=self.case(p);m.update(operator_orientation_deg=0,combined_attempts=len(r.combined),combined_accepted=len(r.combined),combined_errors=[],source_configs=configs())
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);export_combined(r.combined,r.rows,root/'combined.csv');(root/'manifest.json').write_text(json.dumps(m));offline_analysis(root,configs())
            row=summarize_trial(root,p,0,p['points'][0]);self.assertTrue(row['orientation_verified_both']);self.assertIsNotNone(row['pre_temp_c']);self.assertIsNotNone(row['drive_temp_c']);self.assertIsNotNone(row['drive_accel_residual_rms_g'])
            with (root/'combined.csv').open('a') as f:f.write('\n')
            with self.assertRaisesRegex(ValueError,'Report/source'):summarize_trial(root,p,0,p['points'][0])
        self.assertEqual(robust([25]*9+[35])['outliers'],1)
        self.assertIsNone(regression([(25,1)]*5)[0]);self.assertAlmostEqual(regression([(i,2*i) for i in range(5)])[0]['slope_per_c'],2)
    def test_schedule_and_no_retry(self):
        p=fixture();self.assertEqual(len(schedule(p,[])),2)
        self.assertEqual(len(schedule(p,[dict(orientation_deg=0,point_id='point')])),1)
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);calls=[]
            def fail(*a):calls.append(a);raise RuntimeError('mock fault')
            with self.assertRaisesRegex(RuntimeError,'mock fault'):run_campaign(root,p,[],[],launcher=fail,ask=lambda _: 'READY 0',sleep=lambda _:None)
            self.assertEqual(len(calls),1);m=json.loads((root/'campaign.json').read_text());self.assertEqual(m['status'],'stopped_no_retry');self.assertEqual(m['attempts'][0]['status'],'stopped')
    def test_campaign_complete_and_orientation_review(self):
        p=fixture();base=dict(point_id='point',orientation_deg=0,orientation_verified_both=True,baseline_present=False,stribeck_present=False,stribeck_preferred=False,plateau_complete=False,coulomb_mNm=None,viscous_mNm_s_rad=None,speed_min_rpm=None,speed_max_rpm=None,coast_duration_s=.2,coast_temp_c=25.,config_sha256='same')
        for matched in (True,False):
            with tempfile.TemporaryDirectory() as d:
                root=Path(d);rows=[];attempts=[]
                def launch(*args):return dict(base,source_sha256=str(args[-1]),orientation_verified_both=matched)
                if matched:run_campaign(root,p,rows,attempts,launcher=launch,ask=lambda _: 'READY 0',sleep=lambda _:None);self.assertEqual(len(rows),2)
                else:
                    with self.assertRaisesRegex(RuntimeError,'Post-stop orientation'):run_campaign(root,p,rows,attempts,launcher=launch,ask=lambda _: 'READY 0',sleep=lambda _:None)
                    self.assertEqual(len(rows),1);self.assertEqual(attempts[0]['status'],'complete')
    def test_pilot_and_seeded_resume(self):
        p=fixture();p['orientations']=[0,90];p['points'].append(dict(p['points'][0],id='second',trials=3))
        self.assertEqual([(a,pt['id'],i) for a,pt,i in schedule(p,[],True)],[(0,'point',1),(0,'second',1)])
        completed=[dict(orientation_deg=0,point_id='point')]; full=schedule(p,[]); remaining=schedule(p,completed)
        self.assertEqual(remaining,[j for j in full if not(j[0]==0 and j[1]['id']=='point' and j[2]==1)])
        self.assertEqual(len(schedule(p,completed,True)),1)
    def test_deferred_points_preserve_plan_and_remaining(self):
        p=fixture();p['orientations']=[0,90];p['points'].append(dict(p['points'][0],id='long',trials=3))
        original=digest(p);jobs=selected_schedule(p,[],defer_points=['long'])
        self.assertEqual(len(jobs),4);self.assertTrue(all(j[1]['id']=='point' for j in jobs))
        self.assertEqual(jobs,[j for j in schedule(p,[]) if j[1]['id']=='point'])
        with self.assertRaises(ValueError):selected_schedule(p,[],defer_points=['unknown'])
        with self.assertRaises(ValueError):selected_schedule(p,[],pilot=True,defer_points=['long'])
        base=dict(orientation_verified_both=True,baseline_present=False,stribeck_present=False,stribeck_preferred=False,plateau_complete=False,coulomb_mNm=None,viscous_mNm_s_rad=None,speed_min_rpm=None,speed_max_rpm=None,coast_duration_s=.2,coast_temp_c=25.,config_sha256='same')
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);rows=[];attempts=[];prompts=[]
            def mock_launch(root,plan,angle,point,i):return dict(base,point_id=point['id'],orientation_deg=angle,source_sha256=f'{angle}-{point["id"]}-{i}')
            def ask(prompt):prompts.append(prompt);return 'READY 0' if len(prompts)==1 else 'READY 90'
            run_campaign(root,p,rows,attempts,launcher=mock_launch,ask=ask,sleep=lambda _:None,defer_points=['long'])
            m=json.loads((root/'campaign.json').read_text());self.assertEqual(m['status'],'partial_deferred');self.assertEqual(m['plan_sha256'],original)
            self.assertEqual(len(rows),4);self.assertEqual(len(prompts),2);self.assertEqual(len(schedule(p,rows)),6)
            self.assertTrue(all(j[1]['id']=='long' for j in schedule(p,rows)))
            self.assertEqual(digest(p),original)
    def test_deferred_session_stops_on_actual_fault(self):
        p=fixture();p['points'].append(dict(p['points'][0],id='long'))
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);calls=[]
            def fail(*a):calls.append(a);raise RuntimeError('mock fault')
            with self.assertRaisesRegex(RuntimeError,'mock fault'):run_campaign(root,p,[],[],launcher=fail,ask=lambda _: 'READY 0',sleep=lambda _:None,defer_points=['long'])
            self.assertEqual(len(calls),1);self.assertEqual(json.loads((root/'campaign.json').read_text())['status'],'stopped_no_retry')
    def test_preferred_nonlinear_only(self):
        r=dict(point_id='p',orientation_deg=0,orientation_verified_both=True,stribeck_preferred=True,inertia_kg_m2=.0002,stribeck_c_rad_s2=10.,stribeck_excess_rad_s2=2.,stribeck_beta_per_s=.1,stribeck_transition_rad_s=1.,speed_min_rpm=10.,speed_max_rpm=80.)
        v=nonlinear_curves([r,dict(r,orientation_deg=90,stribeck_preferred=False)])
        self.assertEqual(len(v),101);self.assertTrue(all(x['orientation_deg']==0 and x['n']==1 for x in v));self.assertEqual(v[0]['speed_rpm'],10)
    def test_common_domain_and_no_extrapolation(self):
        base=dict(point_id='p',orientation_deg=0,orientation_verified_both=True,baseline_present=True,stribeck_present=False,stribeck_preferred=False,plateau_complete=False,coulomb_mNm=2.,viscous_mNm_s_rad=.1,speed_min_rpm=20.,speed_max_rpm=70.,coast_duration_s=1.,coast_temp_c=25.)
        g,c,t=summaries([base,dict(base,orientation_deg=90,speed_min_rpm=30.,speed_max_rpm=60.)]);self.assertEqual(g[0]['common_min_rpm'],30);self.assertEqual(g[0]['common_max_rpm'],60);self.assertEqual(min(r['speed_rpm'] for r in c),30);self.assertEqual(max(r['speed_rpm'] for r in c),60)
        self.assertTrue(all(x['slope_per_c'] is None for x in t))

if __name__=='__main__':unittest.main()
