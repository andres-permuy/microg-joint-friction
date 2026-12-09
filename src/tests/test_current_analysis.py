"""Verify signed current statistics and conservative plateau coverage offline."""

import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from src.config_loader import load_config
from src.tests.replay_current import audit_file
from src.current_analysis import CurrentObservation, summarize_current


class CurrentAnalysisTests(unittest.TestCase):
    """Check numerical evidence without asserting current calibration."""

    def summarize(self, rows, gap=.3):
        return summarize_current(rows, 1.0, 2.0, gap, .04583)

    def test_signed(self):
        """Preserve negative readings and zeros in the arithmetic mean."""
        r = self.summarize([CurrentObservation(1+i*.25, v) for i,v in enumerate([-.1,0,.02,0,-.02])])
        self.assertAlmostEqual(r["mean_reported_current_a"], -.02)
        self.assertEqual((r["negative_reads"],r["zero_reads"],r["positive_reads"]),(2,2,1))
        self.assertAlmostEqual(r["nominal_signed_electromagnetic_torque_proxy_nm"], -.02*.04583)
        self.assertTrue(r["coverage_pass"])
        self.assertFalse(r["current_calibrated"])
        self.assertFalse(r["independent_samples_verified"])
        self.assertIsNone(r["friction_torque_nm"])

    def test_cached_and_duplicate(self):
        """Count distinct fresh timestamps, not cached copies or duplicate rows."""
        a = CurrentObservation(1.0,.1)
        r = self.summarize([a,a,CurrentObservation(1.0,.9,False),CurrentObservation(1.5,.2),CurrentObservation(2.0,.3)],.5)
        self.assertEqual(r["fresh_reads"],3)
        self.assertEqual(r["cached_rows_in_window"],1)
        self.assertEqual(r["duplicate_fresh_rows_in_window"],1)
        self.assertAlmostEqual(r["mean_reported_current_a"],.2)

    def test_edges_and_gap(self):
        """Reject insufficient temporal coverage, including missing window edges."""
        for times in ([1.5,1.75,2.0],[1.0,1.25,1.5],[1.0,1.25,1.75,2.0]):
            r = self.summarize([CurrentObservation(t,.1) for t in times])
            self.assertFalse(r["coverage_pass"])
            self.assertIsNone(r["nominal_signed_electromagnetic_torque_proxy_nm"])

    def test_empty_and_window(self):
        """Do not fabricate a mean from no in-window fresh readings."""
        r = self.summarize([CurrentObservation(.9,.1),CurrentObservation(1.5,.1,False),CurrentObservation(2.1,.1)])
        self.assertEqual(r["fresh_reads"],0)
        self.assertIsNone(r["mean_reported_current_a"])
        self.assertFalse(r["coverage_pass"])
        self.assertEqual(r["max_gap_including_edges_s"],1)

    def test_order_and_conflict(self):
        """Reject reversed read times and conflicting duplicate values."""
        for rows in ([CurrentObservation(1.5,.1),CurrentObservation(1.4,.1)],
                     [CurrentObservation(1.5,.1),CurrentObservation(1.5,.2)]):
            with self.assertRaises(ValueError):
                self.summarize(rows)

    def test_invalid(self):
        """Reject invalid windows, scales and nonfinite readings."""
        for args in ((2,1,.3,.04583),(1,2,0,.04583),(1,2,.3,0)):
            with self.assertRaises(ValueError):
                summarize_current([], *args)
        with self.assertRaises(ValueError):
            self.summarize([CurrentObservation(1.5,float('nan'))])

    def test_replay(self):
        """Reuse complete speed windows and distinguish cached reads in a CSV replay."""
        with TemporaryDirectory() as directory:
            path = Path(directory)/"synthetic.csv"
            fields = ["phase", "stage_id", "time_s", "commanded_duty_percent",
                      "reported_rpm", "reported_pwm", "current_A", "voltage_V",
                      "status", "fresh_safety", "safety_sample_time_s"]
            with path.open("w", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=fields)
                writer.writeheader()
                for i in range(401):
                    writer.writerow(dict(phase="DRIVE", stage_id=1, time_s=i/100,
                        commanded_duty_percent=5, reported_rpm=200,
                        reported_pwm=round(.05*32767), current_A=-.02,
                        voltage_V=24.2, status="0x02000000", fresh_safety=int(i%5==0),
                        safety_sample_time_s=(i-i%5)/100))
            r, = audit_file(path, load_config("hardware"), load_config("control"))
            self.assertEqual(r["outcome"], "exploratory")
            self.assertEqual(r["current_time_fields"], ["safety_sample_time_s"])
            self.assertGreater(r["current"]["cached_rows_in_window"], 0)
            self.assertEqual(r["current"]["fresh_reads"], r["plateau"]["fresh_current_n"])
            self.assertAlmostEqual(r["current"]["mean_reported_current_a"], -.02)


if __name__ == "__main__":
    unittest.main()
