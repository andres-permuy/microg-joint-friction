"""Test release evidence without a physical motor connection."""

from dataclasses import replace
import unittest

from src.coastdown import ReleaseSample, assess_release
from src.config_loader import load_config


class CoastdownTests(unittest.TestCase):
    """Exercise complete, incomplete and rejected historical observations."""

    def setUp(self):
        """Create a synthetic release, moving zero-output interval and standstill."""
        self.hardware = load_config("hardware")
        self.control = load_config("control")
        self.samples = [ReleaseSample(i/20, min(i, 8), 30.0 if i < 9 else 0.0,
                                      100 if i < 2 else 0, 0.0, 24.2,
                                      0x02000000 if i < 2 else 0x03000000, True)
                        for i in range(20)]

    def assess(self, samples=None):
        """Evaluate synthetic evidence using the configured audit thresholds."""
        return assess_release(self.samples if samples is None else samples,
                              self.hardware, self.control)

    def test_complete(self):
        """Distinguish zero output, coast indicators and confirmed standstill."""
        r = self.assess()
        self.assertEqual(r["outcome"], "indicators_complete")
        self.assertAlmostEqual(r["first_zero_pwm_s"], 0.1)
        self.assertGreater(r["coast_candidate_s"], r["first_zero_pwm_s"])
        self.assertGreater(r["standstill_confirmed_s"], r["coast_candidate_s"])
        self.assertFalse(r["passive_coast_verified"])

    def test_incomplete_release(self):
        """Do not claim zero output when the recording ends during release."""
        r = self.assess(self.samples[:2])
        self.assertEqual(r["outcome"], "incomplete")
        self.assertIsNone(r["first_zero_pwm_s"])

    def test_no_standstill(self):
        """Zero reported speed cannot establish standstill if counts still change."""
        r = self.assess([replace(s, encoder_count=i) for i,s in enumerate(self.samples)])
        self.assertEqual(r["outcome"], "incomplete")
        self.assertIsNone(r["standstill_confirmed_s"])

    def test_cached_electrical(self):
        """Cached readings alone cannot establish a coast candidate."""
        r = self.assess([replace(s, electrical_fresh=i==2) for i,s in enumerate(self.samples)])
        self.assertEqual(r["outcome"], "rejected")
        self.assertIsNone(r["coast_candidate_s"])

    def test_lost_indicators(self):
        """Reject resumed PWM after candidate confirmation."""
        samples = self.samples.copy()
        samples[7] = replace(samples[7], pwm_raw=10)
        self.assertEqual(self.assess(samples)["reason"], "Zero-drive indicators lost")

    def test_fault_and_gap(self):
        """Reject controller warning, excess voltage and acquisition gaps."""
        for changes in ({"status_raw": 0x23070000}, {"bus_voltage_v": 25.0},
                        {"gap_detected": True}, {"time_s": 10.0}):
            with self.subTest(changes=changes):
                samples = self.samples.copy()
                samples[5] = replace(samples[5], **changes)
                self.assertEqual(self.assess(samples)["outcome"], "rejected")

    def test_late_electrical(self):
        """Reject even a fresh read following an excessive electrical gap."""
        samples = [replace(s, electrical_fresh=i in (0, 6))
                   for i,s in enumerate(self.samples)]
        self.assertEqual(self.assess(samples)["reason"], "Electrical observations stale")

    def test_reverse_speed(self):
        """Preserve unexpected negative speed rather than taking its magnitude."""
        samples = self.samples.copy()
        samples[7] = replace(samples[7], speed_rpm=-0.5)
        result = self.assess(samples)
        self.assertEqual(result["outcome"], "rejected")
        self.assertEqual(result["first_negative_speed_rpm"], -0.5)

    def test_invalid_input(self):
        """Reject empty observations and nonfinite measurements."""
        with self.assertRaises(ValueError):
            self.assess([])
        with self.assertRaises(ValueError):
            self.assess([replace(self.samples[0], current_a=float("nan"))])


if __name__ == "__main__":
    unittest.main()
