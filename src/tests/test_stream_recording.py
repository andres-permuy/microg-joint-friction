"""Verify deferred reconstruction of stationary acquisition records."""

import contextlib
import gc
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch
import weakref

from src.tests import check_combined as diagnostic


class StreamRecordingTests(unittest.TestCase):
    def test_roundtrip(self):
        """Preserve accepted and partial rejected records without alteration."""
        rows = [{"slot": 0, "accepted": True, "raw": [1, 2]},
                {"slot": 2, "accepted": False, "errors": {"motor": "timeout"}}]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "frames.jsonl"
            path.write_text("".join(json.dumps(row) + "\n" for row in rows))
            self.assertEqual(diagnostic.read_recorded_frames(path), rows)

    def test_invalid_record(self):
        """Never silently skip a truncated or malformed record."""
        with TemporaryDirectory() as directory:
            path = Path(directory) / "frames.jsonl"
            for bad in ('{"slot":', '[]', '{"accepted": 1}'):
                path.write_text('{"accepted": true}\n' + bad)
                with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "line 2"):
                    diagnostic.read_recorded_frames(path)

    def test_main_streams_and_reloads(self):
        """Prove the sink does not retain frames and exports only after capture."""
        self.check_run(False)

    def test_main_interrupted(self):
        """Preserve completed writes and restore GC after an interrupted run."""
        self.check_run(True)

    def check_run(self, interrupted):
        """Exercise the actual diagnostic entry point with mocked hardware."""
        class Frame(dict):
            pass

        original_gc = gc.isenabled()
        expected = {"slot": 0, "accepted": True}
        during_capture = False

        def schedule(capture, sink, rate, duration):
            nonlocal during_capture
            during_capture = True
            frame = Frame(expected)
            reference = weakref.ref(frame)
            sink(frame)
            del frame
            self.assertIsNone(reference(), "Sink retained an acquisition frame")
            self.assertEqual(gc.isenabled(), original_gc)
            during_capture = False
            if interrupted:
                raise KeyboardInterrupt
            return {"acquired": 1, "missed_slots": 0, "failed": False}

        real_reader = diagnostic.read_recorded_frames

        def read(path):
            self.assertFalse(during_capture)
            self.assertEqual(gc.isenabled(), original_gc)
            return real_reader(path)

        with TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
            results = Path(directory) / "results"
            stack.enter_context(patch.object(diagnostic, "RESULTS", results))
            for name in ("RoboClawInterface", "TeensyInterface", "CombinedAcquisition"):
                mock = stack.enter_context(patch.object(diagnostic, name))
                mock.return_value.__enter__.return_value = MagicMock()
            motor = diagnostic.RoboClawInterface.return_value.__enter__.return_value
            motor.read_configuration.return_value = {}
            teensy = diagnostic.TeensyInterface.return_value.__enter__.return_value
            teensy.check_protocol.return_value = {}
            teensy.port = "mock"
            stack.enter_context(patch.object(diagnostic, "run_scheduled", side_effect=schedule))
            stack.enter_context(patch.object(diagnostic, "read_recorded_frames", side_effect=read))
            stack.enter_context(patch.object(diagnostic, "summarize_gc", return_value={}))
            summary = stack.enter_context(patch.object(diagnostic, "summarize", return_value={}))
            stack.enter_context(patch.object(sys, "argv", ["check_combined", "--label", "mock", "--hz", "100", "--seconds", "1"]))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            self.assertEqual(diagnostic.main(), int(interrupted))
            manifest_path = next(results.glob("*/manifest.json"))
            manifest = json.loads(manifest_path.read_text())
            self.assertEqual(manifest["frames"], 1)
            self.assertEqual(manifest["outcome"], "interrupted" if interrupted else "pass")
            self.assertEqual(manifest["recording_strategy"], "stream_jsonl_then_reload")
            self.assertEqual(summary.call_args.args[0], [expected])
            self.assertTrue(manifest_path.with_name("frames.csv").exists())
        self.assertEqual(gc.isenabled(), original_gc)


if __name__ == "__main__":
    unittest.main()
