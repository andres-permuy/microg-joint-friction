"""Offline validation of the bounded stationary GC diagnostic."""

import gc
import unittest

from src.tests.check_combined import summarize_gc, trace_gc


class GcDiagnosticTests(unittest.TestCase):
    def test_normal_collection(self):
        """Record an explicit collection and restore the original callback list."""
        evidence = {}
        callbacks = list(gc.callbacks)
        enabled = gc.isenabled()
        with trace_gc("normal", evidence):
            gc.collect(0)
        self.assertTrue(evidence["events"])
        event = evidence["events"][-1]
        self.assertEqual(event["generation"], 0)
        self.assertGreaterEqual(event["end_ns"], event["start_ns"])
        self.assertEqual(gc.callbacks, callbacks)
        self.assertEqual(gc.isenabled(), enabled)

    def test_paused_restore(self):
        """Restore both initially enabled and initially disabled states after failure."""
        original = gc.isenabled()
        callbacks = list(gc.callbacks)
        try:
            for enabled in (True, False):
                if enabled:
                    gc.enable()
                else:
                    gc.disable()
                evidence = {}
                with self.assertRaises(KeyboardInterrupt):
                    with trace_gc("paused", evidence):
                        self.assertFalse(gc.isenabled())
                        raise KeyboardInterrupt
                self.assertEqual(gc.isenabled(), enabled)
                self.assertEqual(gc.callbacks, callbacks)
                self.assertEqual(evidence["enabled_after_capture"], enabled)
        finally:
            gc.enable() if original else gc.disable()

    def test_overlap(self):
        """Distinguish long collections inside an overrun from collections outside it."""
        evidence = {"mode": "normal", "events": [
            {"generation": 2, "start_ns": 2_000_000, "end_ns": 14_000_000},
            {"generation": 0, "start_ns": 30_000_000, "end_ns": 32_000_000}]}
        rows = [{"slot": 0, "host_start_ns": 0, "host_end_ns": 16_000_000,
                 "scheduled_ns": 0}]
        result = summarize_gc(evidence, rows, 10_000_000)
        self.assertEqual(result["collection_count"], 2)
        self.assertEqual(result["max_collection_ms"], 12)
        self.assertEqual(result["long_events"][0]["overlapping_overrun_slots"], [0])
        self.assertEqual(result["long_events"][1]["overlapping_capture_slots"], [])

    def test_empty(self):
        """Support interrupted preflight and a run without collection events."""
        self.assertEqual(summarize_gc({}, [], 10_000_000)["max_collection_ms"], 0.0)
        with self.assertRaises(ValueError):
            with trace_gc("invalid", {}):
                pass


if __name__ == "__main__":
    unittest.main()
