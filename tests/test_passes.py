import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from acquisition.combined import configs, check_envelope, export_combined
from acquisition.review import review
from acquisition.window import Window, WindowRun
from fixtures import FakeClock, FakeController, FakeTeensy, MemoryJournal
import run_parabola


class Controller(FakeController):
    def GetDefaultAccels(self, address):
        return True, 6553, 6553, 6553, 6553

    def DutyAccelM1(self, address, rate, duty):
        assert rate == 32768 and duty == 0
        ack = self.DutyM1(address, duty)
        self.pwm = 0  # Synthetic bridge idle with residual wheel speed for coast-window tests.
        return ack


class Tests(unittest.TestCase):
    def trial(self, cue_at=None, mode='normal', max_g=None, cue_word='END', sensor='normal'):
        clock = FakeClock()
        rc = Controller(clock,mode)
        journal = MemoryJournal()
        cfg = configs()
        check_envelope(cfg)
        plan = json.loads((Path(__file__).resolve().parents[1]/'config/release500.json').read_text())
        plan['envelope'].update(qualified_by='test fixture', qualification_reference='offline fixture')
        window = Window(max_g)
        def cue():
            if window.start is None:
                return 'START'
            if cue_at is not None and clock() >= window.start + cue_at:
                return cue_word
        run = WindowRun(rc,journal,FakeTeensy(clock,rc,sensor),cfg,window=window,cue=cue,orientation=0,
                        plan=plan,point=plan['points'][0],target=650,duty_percent=10,clock=clock,sleep=clock.sleep)
        with contextlib.redirect_stdout(io.StringIO()):
            result = run.execute(True)
        return result, rc, window, run

    def test_all_slots_and_backup_dispatch(self):
        class Probe:
            def coast(self, angle):
                return angle
            def onset(self, angle):
                return ('onset',angle)
            def repeat_primary(self):
                return 'backup'
        self.assertEqual([run_parabola.script(i).run(Probe()) for i in range(1,21)],
                         [0]*3+[90]*3+[30]*3+[60]*3+['backup']+[('onset',a) for a in (60,30,90,0)]+['backup']*3)
        with contextlib.redirect_stdout(io.StringIO()),patch('builtins.input',side_effect=['20','6']):
            self.assertEqual(run_parabola.main([]),0)

    def test_timed_ground_pass(self):
        m,rc,w,run = self.trial()
        self.assertEqual(m['outcome'],'complete',m['reason'])
        self.assertTrue(m['final_idle_verified'])
        self.assertEqual(w.end,w.start+20)
        self.assertEqual(rc.writes[-1],0)
        self.assertEqual(run.rows[-1]['phase'],'WINDOW_IDLE')

    def test_early_exit_releases_then_observes_full_stop(self):
        m,rc,w,run = self.trial(.7)
        self.assertEqual(m['reason'],'phase_exit_release')
        self.assertTrue(m['final_idle_verified'])
        self.assertGreater(m['post_standstill_complete_time_s']+run.t0,w.end)
        zero = rc.writes.index(0)
        self.assertTrue(all(d == 0 for d in rc.writes[zero:]))

    def test_eof_after_start(self):
        m,rc,w,_ = self.trial(.7, cue_word='DISCONNECT')
        self.assertEqual(w.reason,'DISCONNECT')
        self.assertTrue(m['final_idle_verified'])

    def test_wrong_angle_or_no_reduced_g_rejects_before_motion(self):
        for kwargs in [dict(max_g=.1),dict(sensor='wrong_angle')]:
            m,rc,w,_ = self.trial(**kwargs)
            self.assertTrue(m['fault_latched'])
            self.assertEqual(rc.writes,[])

    def test_fault_latches_and_archivable_data_remain(self):
        m,rc,w,run = self.trial(mode='voltage')
        self.assertTrue(m['fault_latched'])
        self.assertEqual(rc.writes[-1],0)
        self.assertFalse(m['final_idle_verified'])
        self.assertTrue(run.rows)

    def test_force_exit_does_not_reopen(self):
        w = Window(.1)
        w.start_at(42,.03)
        w.observe(43,.04)
        w.observe(44,.15)
        w.observe(45,.01)
        self.assertEqual((w.start,w.end,w.reason),(42,44,'specific-force exit'))
        with self.assertRaises(ValueError):
            w.start_at(46,.03)

    def test_review_clips_to_both_sensor_clocks(self):
        m,rc,w,run = self.trial()
        m.update(operator_orientation_deg=0, source_configs=configs(), orientation_screen=run.orientation_screen,
                 combined_attempts=len(run.rows),combined_accepted=len(run.rows))
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            export_combined(run.combined,run.rows,root/'combined.csv')
            manifest = root/'manifest.json'
            manifest.write_text(json.dumps(m))
            baseline = review(root,0)
            self.assertTrue(baseline['usable_window'])
            start,end = baseline['eligible_encoder_bounds_s']
            m['phase_window']['end_monotonic_s'] = (start+end)/2
            manifest.write_text(json.dumps(m))
            clipped = review(root,0)
            self.assertLess(clipped['eligible_samples'],baseline['eligible_samples'])
            self.assertLess(clipped['eligible_encoder_bounds_s'][-1],(start+end)/2)
            self.assertFalse(clipped['stop_inside_window'])
            m['phase_window']['end_monotonic_s'] = start
            manifest.write_text(json.dumps(m))
            self.assertFalse(review(root,0)['usable_window'])
            m['fault_latched'] = True
            manifest.write_text(json.dumps(m))
            with self.assertRaisesRegex(ValueError,'faulted'):
                review(root,0)

    def test_interactive_menu_can_choose_ground_and_cancel_before_hardware(self):
        answers = ['1','G','']
        with contextlib.redirect_stdout(io.StringIO()), patch('sys.stdin.isatty',return_value=True), patch('builtins.input',side_effect=answers):
            self.assertEqual(run_parabola.main([]),1)
