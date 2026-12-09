"""Offline RPM-targeting tests using synthetic forward telemetry only."""

from copy import deepcopy
import math
import unittest
from unittest.mock import patch

from src.config_loader import ConfigError, load_config, validate_config
from src.motor_control import MotorTrial, TrialState
from src.roboclaw_interface import MotorFrame
from src.rpm_targeting import DUTY_FULL_SCALE, RpmTargeter


class RpmTargetingTests(unittest.TestCase):
    """Verify historical interpolation, bounded trim and lifecycle integration."""

    def setUp(self):
        """Load the offline target configuration and prevent hardware access."""
        self.control = load_config("control")
        self.settings = self.control["rpm_targeting"]
        self.target = self.settings["default_target_rpm"]
        self.targeter = RpmTargeter(self.control, 2000, self.target)
        self.now = 0
        guard = patch("src.roboclaw_interface.RoboClawInterface.__enter__",
                      side_effect=AssertionError("Physical hardware is forbidden"))
        guard.start()
        self.addCleanup(guard.stop)

    def observe(self, rpm, samples=21):
        """Submit a synthetic constant or changing speed series.

        Args:
            rpm: Constant speed or function of sample index.
            samples: Number of observations, spaced by 100 ms.

        Returns:
            Last offline RPM decision.
        """
        for i in range(samples):
            self.now += 100_000_000
            result = self.targeter.update(rpm(i) if callable(rpm) else rpm, self.now)
        return result

    def test_interpolation(self):
        """Interpolate within the historical map without changing its source values."""
        expected = 5 + (300 - 222.8447368421) * 5 / (488.9447368421 - 222.8447368421)
        self.assertAlmostEqual(self.targeter.feedforward_percent, expected)
        self.assertEqual(self.targeter.duty_raw, round(expected * DUTY_FULL_SCALE / 100))
        point = RpmTargeter(self.control, 2000, self.settings["calibration_points"][0][1])
        self.assertEqual(point.feedforward_percent, 5)
        self.assertAlmostEqual(RpmTargeter(self.control, 2500, 240).feedforward_percent, expected)

    def test_target_envelope(self):
        """Reject extrapolation, infeasible feedforward, overspeed and malformed targets."""
        for target in (0, -300, 100, 420, 450, 5000, math.nan, math.inf, True):
            with self.subTest(target=target), self.assertRaises(ValueError):
                RpmTargeter(self.control, 2000, target)
        for cpr in (0, -1, True):
            with self.assertRaises(ValueError):
                RpmTargeter(self.control, cpr, self.target)

    def test_invalid_config(self):
        """Reject malformed maps, overlapping timing and invalid simulation limits."""
        for changes in ({"calibration_points": [[5, 200], [4, 300]]},
                        {"calibration_points": [[5, 200], [10, math.inf]]},
                        {"calibration_points": [[True, 200], [10, 300]]},
                        {"calibration_points": [[5, 200], [10, 200]]},
                        {"simulation_max_pwm_raw": 40000},
                        {"trim_interval_s": 0.1}, {"max_trim_percent": -1},
                        {"default_target_rpm": 450}):
            config = deepcopy(self.control)
            config["rpm_targeting"].update(changes)
            with self.subTest(changes=changes), self.assertRaises(ConfigError):
                validate_config("control", config)

    def test_deadband(self):
        """Hold feedforward within the target band and avoid premature trim."""
        initial = self.targeter.duty_raw
        self.assertEqual(self.observe(self.target - 50, 10).duty_raw, initial)
        self.assertEqual(self.observe(self.target - 5, 21).duty_raw, initial)
        self.assertEqual(self.targeter.trim_count, 0)

    def test_trim_both_directions(self):
        """Limit each correction, reset its observation window and honor the interval."""
        initial = self.targeter.duty_raw
        step = math.floor(self.settings["max_trim_percent"] * DUTY_FULL_SCALE / 100)
        result = self.observe(self.target - 70)
        self.assertEqual(result.duty_raw, initial + step)
        self.assertEqual(self.targeter.trim_count, 1)
        self.assertEqual(self.observe(self.target + 70, 10).duty_raw, initial + step)
        self.assertEqual(self.observe(self.target + 70, 10).duty_raw, initial)
        self.assertEqual(self.targeter.trim_count, 2)

    def test_changing_speed(self):
        """Defer trim during a continuing ramp even if error remains large."""
        initial = self.targeter.duty_raw
        result = self.observe(lambda i: 100 + i * 3)
        self.assertEqual(result.duty_raw, initial)
        self.assertIn("changing", result.reason)

    def test_saturation(self):
        """Never trim beyond the synthetic ceiling or below the historical duty floor."""
        for _ in range(30):
            self.observe(0)
        self.assertEqual(self.targeter.duty_raw, self.targeter.max_raw)
        for _ in range(30):
            self.observe(400)
        self.assertEqual(self.targeter.duty_raw, self.targeter.min_raw)

    def test_synthetic_plant_response(self):
        """Reduce a simulated load-induced RPM error without leaving the envelope."""
        # Artificial plant: linear first-bracket response with an imposed 35 RPM loss.
        (d0, r0), (d1, r1) = self.settings["calibration_points"][:2]
        gain = (r1 - r0) / (d1 - d0)
        rpm = 0.0
        period_s = 0.01
        lag_s = 0.15
        for _ in range(round(self.settings["simulation_drive_duration_s"] / period_s)):
            duty = 100 * self.targeter.duty_raw / DUTY_FULL_SCALE
            equilibrium = max(0.0, r0 + gain * (duty - d0) - 35.0)
            rpm += (equilibrium - rpm) * (1 - math.exp(-period_s / lag_s))
            self.now += round(period_s * 1e9)
            decision = self.targeter.update(rpm, self.now)
            self.assertLessEqual(decision.duty_raw, self.targeter.max_raw)
            self.assertGreaterEqual(decision.duty_raw, self.targeter.min_raw)
        self.assertGreater(self.targeter.trim_count, 0)
        self.assertLessEqual(abs(rpm - self.target), self.targeter.band_rpm)
        self.assertIsNotNone(decision.mean_rpm)
        self.assertIsNotNone(decision.slope_rpm_s)

    def test_invalid_observation(self):
        """Reject nonfinite, reverse and overspeed observations and duplicate timestamps."""
        self.observe(300, 1)
        for rpm in (-1, math.nan, math.inf, 451, True):
            with self.assertRaises(ValueError):
                self.targeter.update(rpm, self.now + 1)
        with self.assertRaises(ValueError):
            self.targeter.update(300, self.now)

    def test_lifecycle(self):
        """Drive a synthetic speed, trim, release, coast and verify standstill."""
        hardware = load_config("hardware")
        calibration = load_config("calibration")
        calibration["motor"]["counts_per_revolution"] = 2000
        actual = {k: v for k, v in hardware["roboclaw"].items()
                  if k.startswith("expected_") and k != "expected_idle_status"}
        trial = MotorTrial(hardware, calibration, self.control, actual, target_rpm=self.target)
        count = 0
        now = 0

        def sample(rpm=0, pwm=0, release=False, fault=False):
            """Create a synthetic observation with matched encoder displacement.

            Args:
                rpm: Simulated RPM.
                pwm: Simulated applied duty.
                release: Request release.
                fault: Inject a controller fault status.

            Returns:
                Trial decision after the observation.
            """
            nonlocal count, now
            now += 100_000_000
            count = (count + round(rpm * 2000 / 600)) % 2**32
            start = now - 2_000_000
            status = 0x23070000 if fault else (0x02000000 if pwm else 0x03000000)
            frame = MotorFrame(count, 128, round(rpm * 2000 / 60), 0 if rpm else 1,
                               (pwm, 0), (0, 0), 242, status, start, now,
                               {"ReadEncM1": (start, start + 300_000)})
            return trial.step(frame, now, release_requested=release)

        for _ in range(5):
            decision = sample()
        self.assertEqual(decision.state, TrialState.DRIVE)
        initial = decision.simulated_duty_raw
        for _ in range(21):
            decision = sample(250, initial)
        self.assertGreater(decision.simulated_duty_raw, initial)
        self.assertEqual(trial.targeter.trim_count, 1)
        decision = sample(300, decision.simulated_duty_raw, release=True)
        self.assertEqual((decision.state, decision.simulated_duty_raw), (TrialState.RELEASE, 0))
        self.assertEqual(sample(250, 100).state, TrialState.RELEASE)
        self.assertEqual(sample(200).state, TrialState.RELEASE)
        self.assertEqual(sample(100).state, TrialState.COAST_CANDIDATE)
        for _ in range(4):
            decision = sample()
        self.assertEqual((decision.state, decision.simulated_duty_raw), (TrialState.COMPLETE, 0))
        self.assertEqual(trial.targeter.trim_count, 1)
        self.assertEqual(self.control["simulation"]["max_pwm_raw"], 1000)
        # An RPM-mode fault must also latch zero rather than returning to target control.
        trial = MotorTrial(hardware, calibration, self.control, actual, target_rpm=self.target)
        for _ in range(5):
            decision = sample()
        self.assertEqual(decision.state, TrialState.DRIVE)
        self.assertEqual(sample(fault=True).state, TrialState.FAULT)
        self.assertEqual(sample().simulated_duty_raw, 0)


if __name__ == "__main__":
    unittest.main()
