"""Test the plateau detector with synthetic timestamps and no hardware."""

from copy import deepcopy
import math
import unittest

from src.config_loader import ConfigError, load_config, validate_config
from src.steady_state import PlateauObservation, PlateauState, SteadyStateDetector


class SteadyStateTests(unittest.TestCase):
    """Verify continuous speed stability and invalidation of measurement windows."""

    def setUp(self):
        self.control = load_config("control")
        self.detector = SteadyStateDetector(self.control, 300)
        self.i = 0

    def sample(self, rpm=300, command=2113, pwm=2113, valid=True, ticks=1):
        """Submit one sample on a synthetic 20 Hz clock."""
        self.i += ticks
        return self.detector.update(PlateauObservation(self.i/20, rpm, command, pwm, valid))

    def fill(self, count=60, **kwargs):
        """Submit a series of constant observations."""
        for _ in range(count):
            result = self.sample(**kwargs)
        return result

    def test_lifecycle(self):
        """Require a full window, confirmation dwell and continuous measurement."""
        self.assertEqual(self.fill(20).state, PlateauState.SETTLE)
        self.assertEqual(self.sample().state, PlateauState.CONFIRM)
        self.assertEqual(self.fill(10).state, PlateauState.MEASURE)
        result = self.fill(20)
        self.assertEqual(result.state, PlateauState.COMPLETE)
        self.assertAlmostEqual(result.measurement_end_s-result.measurement_start_s, 1)
        self.assertEqual(result.mean_rpm, 300)
        self.assertEqual(result.sd_rpm, 0)

    def test_ramp(self):
        """A ramp inside the target band is not a plateau."""
        for i in range(60):
            result = self.sample(290+i*.2)
        self.assertEqual(result.state, PlateauState.SETTLE)
        self.assertAlmostEqual(result.slope_rpm_s, 4)

    def test_noise(self):
        """Reject excessive dispersion even when mean and slope are acceptable."""
        for i in range(60):
            result = self.sample(300+(-1)**i*8)
        self.assertEqual(result.state, PlateauState.SETTLE)
        self.assertGreater(result.sd_rpm, 3)

    def test_wrong_target(self):
        """Distinguish stable speed from achieving an explicit RPM target."""
        self.assertEqual(self.fill(rpm=280).state, PlateauState.SETTLE)
        self.detector = SteadyStateDetector(self.control)
        self.assertEqual(self.fill(rpm=280).state, PlateauState.COMPLETE)

    def test_command_change(self):
        """Discard all evidence following a duty change, even if speed is unchanged."""
        self.assertEqual(self.fill().state, PlateauState.COMPLETE)
        self.assertEqual(self.sample(command=2120, pwm=2120).state, PlateauState.SETTLE)
        self.assertEqual(self.fill(49, command=2120, pwm=2120).state, PlateauState.MEASURE)
        self.assertEqual(self.sample(command=2120, pwm=2120).state, PlateauState.COMPLETE)

    def test_pwm_and_freshness(self):
        """Do not certify a plateau while applied PWM ramps or becomes stale."""
        self.assertEqual(self.fill(pwm=2100).state, PlateauState.SETTLE)
        self.assertEqual(self.fill().state, PlateauState.COMPLETE)
        self.assertEqual(self.fill(5, pwm=None).state, PlateauState.SETTLE)
        self.assertEqual(self.sample().state, PlateauState.SETTLE)
        for i in range(60):
            result = self.sample(pwm=2113 if i%2 == 0 else None)
        self.assertEqual(result.state, PlateauState.COMPLETE)

    def test_gap(self):
        """A gap resets the whole plateau rather than continuing an old dwell."""
        self.assertEqual(self.fill().state, PlateauState.COMPLETE)
        self.assertEqual(self.sample(ticks=5).state, PlateauState.SETTLE)
        self.assertEqual(self.fill(49).state, PlateauState.MEASURE)
        self.assertEqual(self.sample().state, PlateauState.COMPLETE)

    def test_invalid_and_release(self):
        """Reject invalid telemetry, stop or reverse and restart from settling."""
        self.assertEqual(self.fill().state, PlateauState.COMPLETE)
        self.assertEqual(self.sample(valid=False).state, PlateauState.SETTLE)
        self.assertEqual(self.fill(command=0, pwm=0).state, PlateauState.SETTLE)
        self.assertEqual(self.fill(rpm=-.1).state, PlateauState.SETTLE)
        self.assertEqual(self.fill(rpm=0).state, PlateauState.SETTLE)
        self.assertEqual(self.sample().state, PlateauState.SETTLE)

    def test_measurement_interrupted(self):
        """An unstable window during measurement requires a new confirmation."""
        self.assertEqual(self.fill(35).state, PlateauState.MEASURE)
        self.assertEqual(self.sample(rpm=320).state, PlateauState.SETTLE)
        self.assertEqual(self.fill(20).state, PlateauState.SETTLE)
        self.assertEqual(self.sample().state, PlateauState.CONFIRM)
        self.assertEqual(self.fill(30).state, PlateauState.COMPLETE)

    def test_sparse_window(self):
        """Insufficient sample coverage invalidates dwell even without a large gap."""
        self.assertEqual(self.fill().state, PlateauState.COMPLETE)
        self.assertEqual(self.fill(20, ticks=2).state, PlateauState.SETTLE)
        self.assertEqual(self.fill(12).state, PlateauState.CONFIRM)
        self.assertNotEqual(self.fill(10).state, PlateauState.COMPLETE)

    def test_invalid_inputs(self):
        """Reject malformed observations and duplicate timestamps."""
        for values in ((math.nan, 2113, 2113), (300, True, 2113), (300, 2113, 99999)):
            with self.assertRaises(ValueError):
                self.sample(*values)
        self.sample()
        with self.assertRaises(ValueError):
            self.sample(ticks=0)
        with self.assertRaises(ValueError):
            SteadyStateDetector(self.control, math.inf)

    def test_config(self):
        """Reject impossible window and malformed thresholds."""
        for change in ({"min_samples": 2}, {"max_gap_s": 1.0}, {"rel_sd_percent": 100},
                       {"pwm_tolerance_raw": -1}, {"measurement_s": 12}, {"window_s": math.nan}):
            control = deepcopy(self.control)
            control["steady_state"].update(change)
            with self.subTest(change=change), self.assertRaises(ConfigError):
                validate_config("control", control)


if __name__ == "__main__":
    unittest.main()
