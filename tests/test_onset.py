import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from acquisition import motor, onset
from acquisition.combined import configs, export_combined
from acquisition.results import publish
from acquisition.window import Window
from fixtures import FakeClock, FakeTeensy, MemoryJournal
from test_passes import Controller
import run_parabola


class MovingController(Controller):
    def advance(self):
        if self.cmd >= motor.raw_duty(1) and self.pwm > motor.raw_duty(.8):
            self.rpm = 12
        super().advance()


class OnsetTests(unittest.TestCase):
    def run_pass(self, moving=True, scenario='normal', end_s=None):
        clock = FakeClock()
        rc = (MovingController if moving else Controller)(clock,scenario)
        cfg = configs()
        base = json.loads((Path(onset.__file__).parents[1]/'config/release500.json').read_text())
        plan = onset.onset_plan(base)
        plan['envelope'].update(qualified_by='fixture',qualification_reference='offline')
        w = Window(None)
        def cue():
            if w.start is None:
                return 'START'
            if end_s and clock() >= w.start+end_s:
                return 'END'
        run = onset.OnsetRun(rc,MemoryJournal(),FakeTeensy(clock,rc),cfg,orientation=0,
                             clock=clock,sleep=clock.sleep,window=w,cue=cue,plan=plan,
                             point=plan['points'][0],target=30,duty_percent=3)
        with contextlib.redirect_stdout(io.StringIO()):
            m = run.execute(True)
        m.update(mode='ground',slot=17,primary=17,operator_orientation_deg=0,source_configs=cfg,
                 orientation_screen=run.orientation_screen,combined_attempts=len(run.combined),
                 combined_accepted=sum(r['accepted'] for r in run.combined))
        return run,m,rc

    def test_onset_replays_from_raw_counts_and_pwm(self):
        run,m,rc = self.run_pass()
        self.assertEqual(m['reason'],'encoder_onset')
        self.assertTrue(m['final_idle_verified'])
        self.assertLessEqual(max(rc.writes),motor.raw_duty(3))
        self.assertTrue(all(d == 0 for d in rc.writes[rc.writes.index(0):]))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root/'capture'
            source.mkdir()
            (source/'manifest.json').write_text(json.dumps(m))
            export_combined(run.combined,run.rows,source/'combined.csv')
            dest, result = publish(source,17,17,0,root=root/'results')
            self.assertTrue(result['usable_window'])
            self.assertEqual(result['event'],m['breakaway_screen'])
            self.assertAlmostEqual(result['event']['applied_pwm_percent'],1.0,places=2)
            self.assertIsNone(json.loads((dest/'model.json').read_text())['breakaway_torque_mNm'])
            self.assertEqual(publish(source,17,17,0,root=root/'results')[0],dest)
            self.assertFalse((dest/'curve.csv').exists())

    def test_no_motion_retains_cap_and_no_torque(self):
        run,m,rc = self.run_pass(False)
        self.assertEqual(m['reason'],'no_confirmed_onset_at_cap')
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            export_combined(run.combined,run.rows,folder/'combined.csv')
            result=onset.review(folder,m)
            self.assertTrue(result['usable_window'])
            self.assertEqual(result['status'],'no_confirmed_onset_at_cap')
            self.assertIsNone(result['event'])

    def test_cancel_during_rest_and_ramp(self):
        for end in (.5,2.3):
            _,m,rc = self.run_pass(end_s=end)
            self.assertEqual(m['reason'],'phase_exit_release')
            self.assertTrue(m['final_idle_verified'])
            if end < onset.REST_S:
                self.assertFalse(any(rc.writes))
            self.assertTrue(all(d == 0 for d in rc.writes[rc.writes.index(0):]))

    def test_voltage_trip_ends_ramp(self):
        _,m,rc=self.run_pass(scenario='voltage')
        self.assertTrue(m['fault_latched'])
        self.assertEqual(rc.writes[-1],0)
        self.assertFalse(m['final_idle_verified'])

    def test_replay_of_old_backup_and_new_repeat(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            (p/'manifest.json').write_text(json.dumps(dict(slot=14,primary=1,operator_orientation_deg=0,
                mode='ground',outcome='fault',reason='saved',fault_latched=True,final_idle_verified=False)))
            from unittest.mock import patch
            with patch('acquisition.results.RESULTS',p/'results'), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(run_parabola.main(['--slot','14','--replay',tmp]),1)
            self.assertEqual(len(list((p/'results'/'ground').glob('pass_14_*'))),1)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(run_parabola.main(['--slot','20','--repeat','17','--preview']),0)
