import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_passes
from acquisition.combined import configs, export_combined
from acquisition.results import publish, checksum
import run_parabola


class ResultTests(unittest.TestCase):
    def test_python3_selects_checkout_interpreter_before_menu(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root/'run_parabola.py'
            python = root/'.venv/bin/python'
            python.parent.mkdir(parents=True)
            python.touch(mode=0o755)
            with patch.object(run_parabola,'__file__',str(script)), patch.object(run_parabola.os,'execv') as execute, patch('sys.argv',[str(script),'--ground']):
                run_parabola.use_checkout_python()
                execute.assert_called_once_with(str(python),[str(python),str(script),'--ground'])
                execute.reset_mock()
                with patch('sys.prefix',str(root/'.venv')):
                    run_parabola.use_checkout_python()
                execute.assert_not_called()

    def test_fit_is_bounded_by_window_and_published_once(self):
        manifest, _, _, run = test_passes.Tests().trial()
        manifest.update(slot=13, primary=1, mode='ground', operator_orientation_deg=0, source_configs=configs(),
                        orientation_screen=run.orientation_screen, combined_attempts=len(run.rows),combined_accepted=len(run.rows))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            capture = root/'capture'
            capture.mkdir()
            export_combined(run.combined,run.rows,capture/'combined.csv')
            (capture/'manifest.json').write_text(json.dumps(manifest))
            result, window = publish(capture,13,1,0,root=root/'results')
            model = json.loads((result/'model.json').read_text())
            self.assertTrue(window['usable_window'])
            self.assertEqual(model['baseline']['samples'],window['eligible_samples'])
            self.assertAlmostEqual(model['baseline']['duration_s'],window['eligible_duration_s'])
            self.assertEqual(checksum(result/'combined.csv'),window['combined_sha256'])
            for name in ('model.svg','curve.csv','positions.csv','derivatives.csv'):
                self.assertTrue((result/name).is_file())
            with patch('acquisition.results.compare_models',side_effect=AssertionError):
                self.assertEqual(publish(capture,13,1,0,root=root/'results')[0],result)
            with self.assertRaisesRegex(ValueError,'slot/primary'):
                publish(capture,13,2,0,root=root/'results')
            (result/'curve.csv').write_text('changed')
            with self.assertRaisesRegex(ValueError,'checksum mismatch'):
                publish(capture,13,1,0,root=root/'results')

    def test_fault_record_has_no_fitted_coefficients(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root/'capture'
            source.mkdir()
            (source/'manifest.json').write_text(json.dumps(dict(slot=1,primary=1,mode='ground',
                operator_orientation_deg=0,outcome='fault',reason='telemetry timeout',final_idle_verified=False)))
            dest, window = publish(source,1,1,0,root=root/'results')
            self.assertFalse(window['usable_window'])
            self.assertIsNone(json.loads((dest/'model.json').read_text())['stribeck'])
            self.assertFalse((dest/'model.svg').exists())
