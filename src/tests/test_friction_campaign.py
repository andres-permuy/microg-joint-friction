"""Offline campaign orchestration tests; no motor connections."""
import json
import io
from unittest.mock import patch
from pathlib import Path
import tempfile
import unittest
from experiment_scripts import friction_campaign as c


def row(a, i):
    return dict(orientation_deg=a,source_sha256=f'{a}-{i}',config_sha256='same',
        coast_duration_s=.87,current_min_A=-.86,baseline_present=True,stribeck_present=False,
        conditional_torque_50rpm_mNm=2.5)


class CampaignTests(unittest.TestCase):
    def test_skip_existing_and_repeat(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); rows=[row(0,i) for i in range(1,4)]; calls=[]; prompts=[]
            def launch(root,a,i): calls.append((a,i)); return row(a,i)
            def ask(s): prompts.append(s); return 'READY 90'
            c.run_campaign(root,rows,[0,90],3,5,launch,ask,lambda _:None)
            self.assertEqual(calls,[(90,1),(90,2),(90,3)]); self.assertEqual(len(prompts),1)
            self.assertEqual(json.loads((root/'campaign.json').read_text())['status'],'complete')
    def test_stop_on_child_failure(self):
        with tempfile.TemporaryDirectory() as d:
            calls=[]
            def launch(root,a,i): calls.append(i); raise RuntimeError('fault')
            with self.assertRaises(RuntimeError): c.run_campaign(Path(d),[],[0,90],3,5,launch,lambda _: 'READY 0',lambda _:None)
            self.assertEqual(calls,[1]); self.assertEqual(json.loads((Path(d)/'campaign.json').read_text())['status'],'stopped_no_retry')
    def test_declined_orientation(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(RuntimeError): c.run_campaign(Path(d),[],[90],3,5,lambda *x:self.fail('launched'),lambda _: 'NO',lambda _:None)
    def test_duplicate_and_config_drift(self):
        rows=[row(0,1)]
        with self.assertRaises(ValueError): c.add_trial(rows,row(0,1))
        r=row(90,1); r['config_sha256']='different'
        with self.assertRaises(ValueError): c.add_trial(rows,r)
    def test_capture_missing_report_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(FileNotFoundError): c.read_trial(d)

    def test_ready_typo_requires_explicit_confirmation(self):
        with tempfile.TemporaryDirectory() as d:
            answers=iter(['READY','READY 60']); calls=[]
            def launch(root,a,i): calls.append((a,i)); return row(a,i)
            c.run_campaign(Path(d),[],[60],1,5,launch,lambda _:next(answers),lambda _:None)
            self.assertEqual(calls,[(60,1)])

    def test_resume_checkpoint_revalidates(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); saved=[dict(row(0,1),directory='old/0'),dict(row(60,1),directory='old/60')]
            c.write_summary(root,saved,'stopped_no_retry','electrical cutoff')
            with patch.object(c,'read_trial',side_effect=saved) as read:
                recovered=c.load_checkpoint(root)
                self.assertEqual(recovered,saved); self.assertEqual(read.call_count,2)
            altered=dict(saved[0],source_sha256='changed')
            with patch.object(c,'read_trial',return_value=altered):
                with self.assertRaisesRegex(ValueError,'changed'): c.load_checkpoint(root)
            new=root/'new'; new.mkdir(); calls=[]
            def launch(root,a,i): calls.append((a,i)); return row(a,i)
            c.run_campaign(new,recovered,[60],3,5,launch,lambda _:'READY 60',lambda _:None)
            self.assertEqual(calls,[(60,2),(60,3)])
            self.assertEqual(json.loads((root/'campaign.json').read_text())['status'],'stopped_no_retry')

    def test_nonlinear_presence_not_preference(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); a=dict(row(90,1),stribeck_present=True,stribeck_screening_preferred=False)
            c.write_summary(root,[a],'complete')
            group=next(g for g in json.loads((root/'campaign.json').read_text())['orientations'] if g['orientation_deg']==90)
            self.assertEqual(group['stribeck_fits'],1); self.assertEqual(group['stribeck_screening_preferred'],0)

    def test_child_failure_diagnostic_and_log(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            class Child:
                stdout=io.StringIO('FAULT: Fault: electrical cutoff\nIDLE NOT VERIFIED.\n')
                def wait(self): return 1
            def popen(*args,**kwargs):
                dest=root/'angle_60_trial_02'/'combined_commissioning_test'; dest.mkdir()
                (dest/'manifest.json').write_text(json.dumps(dict(reason='Fault: electrical cutoff',current_min_A=-1.04,final_idle_verified=False)))
                return Child()
            with patch.object(c.subprocess,'Popen',side_effect=popen):
                with self.assertRaisesRegex(RuntimeError,'minimum current -1.04 A'): c.launch_trial(root,60,2)
            self.assertIn('electrical cutoff',(root/'angle_60_trial_02'/'console.log').read_text())
