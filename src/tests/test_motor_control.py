"""Offline lifecycle and fault injection tests; no physical device is opened."""

from dataclasses import replace
import unittest
from unittest.mock import patch

from src.config_loader import ConfigError, load_config, validate_config
from src.motor_control import MotorTrial, TrialState
from src.roboclaw_interface import MotorFrame


class MotorControlTests(unittest.TestCase):
    """Exercise synthetic normal and faulty motor trajectories."""

    def setUp(self):
        """Create a new simulated trial with verified configuration values."""
        self.hardware = load_config("hardware")
        self.calibration = load_config("calibration")
        self.control = load_config("control")
        self.calibration["motor"]["counts_per_revolution"] = None
        self.actual = {key: value for key, value in self.hardware["roboclaw"].items()
                       if key.startswith("expected_") and key != "expected_idle_status"}
        # Detect even accidental hardware connection attempts during these tests.
        guard = patch("src.roboclaw_interface.RoboClawInterface.__enter__",
                      side_effect=AssertionError("Physical hardware is forbidden"))
        guard.start()
        self.addCleanup(guard.stop)
        self.trial = MotorTrial(self.hardware, self.calibration, self.control, self.actual)
        self.now = 1_000_000_000
        self.count = 2**32 - 2

    def sample(self, *, delta=0, speed=0, pwm=0, status=0x03000000,
               release=False, **changes):
        """Submit one synthetic observation at a 100 ms interval.

        Args:
            delta: Encoder increment, including possible wrap.
            speed: Raw forward speed in counts per second.
            pwm: Reported M1 PWM.
            status: Controller status bitmask.
            release: Request simulated release.
            changes: Overrides for malformed or faulty raw frame fields.

        Returns:
            Trial decision after the observation.
        """
        self.now += 100_000_000
        self.count = (self.count + delta) % 2**32
        start = self.now - 2_000_000
        frame = MotorFrame(self.count, 128, speed, 0 if speed else 1,
                           (pwm, 0), (0, 0), 242, status, start, self.now,
                           {"ReadEncM1": (start, start + 300_000)})
        return self.trial.step(replace(frame, **changes), self.now,
                               release_requested=release)

    def reach_drive(self):
        """Observe sustained stationary preflight before simulated drive."""
        for _ in range(6):
            decision = self.sample()
            if decision.state == TrialState.DRIVE:
                self.assertEqual(decision.simulated_duty_raw, 655)
                return
        self.fail("Did not reach simulated drive")

    def test_normal_lifecycle(self):
        """Keep release transient separate from coast and sustained standstill."""
        self.reach_drive()
        decision = self.sample(delta=100, speed=1000, pwm=655, status=0x02000000)
        self.assertEqual(decision.state, TrialState.DRIVE)
        decision = self.sample(delta=100, speed=1000, pwm=655, status=0x02000000, release=True)
        self.assertEqual((decision.state, decision.simulated_duty_raw), (TrialState.RELEASE, 0))
        self.assertEqual(self.sample(delta=80, speed=800, pwm=200, status=0x02000000).state,
                         TrialState.RELEASE)
        self.assertEqual(self.sample(delta=60, speed=600).state, TrialState.RELEASE)
        self.assertEqual(self.sample(delta=40, speed=400).state, TrialState.COAST_CANDIDATE)
        self.assertEqual(self.sample(delta=10, speed=100).state, TrialState.COAST_CANDIDATE)
        for _ in range(3):
            self.assertEqual(self.sample().state, TrialState.COAST_CANDIDATE)
        self.assertEqual(self.sample().state, TrialState.COMPLETE)
        self.assertEqual(self.sample().simulated_duty_raw, 0)

    def test_configuration(self):
        """Reject baseline mismatch and invalid simulation limits before execution."""
        self.actual["expected_firmware"] = "different firmware"
        with self.assertRaisesRegex(RuntimeError, "Configuration mismatch"):
            MotorTrial(self.hardware, self.calibration, self.control, self.actual)
        self.control["simulation"]["duty_raw"] = 40000
        with self.assertRaises(ConfigError):
            validate_config("control", self.control)

    def test_preflight_motion(self):
        """Reject nonstationary preflight and latch zero intent permanently."""
        self.sample()
        result = self.sample(delta=1)
        self.assertEqual(result.state, TrialState.FAULT)
        self.assertEqual(result.simulated_duty_raw, 0)
        self.assertEqual(self.sample().state, TrialState.FAULT)

    def test_fault_injection(self):
        """Reject status, current, voltage, PWM, direction, speed and timestamp faults."""
        cases = (
            {"status": 0x23070000}, {"status": 0},
            {"current_ca": (179, 0)}, {"current_ca": (-100, 0)},
            {"current_ca": (0, 6)}, {"bus_voltage_dv": 245}, {"bus_voltage_dv": 216},
            {"pwm_raw": (0, 1)}, {"pwm": 1001}, {"speed": 10001},
            {"speed": 100, "speed_status_raw": 1}, {"delta": -1}, {"delta": 1001},
            {"host_start_ns": 0}, {"transaction_windows_ns": {}},
            {"speed_raw": float("nan")},
        )
        for changes in cases:
            with self.subTest(changes=changes):
                self.trial = MotorTrial(self.hardware, self.calibration, self.control, self.actual)
                self.reach_drive()
                result = self.sample(**changes)
                self.assertEqual(result.state, TrialState.FAULT)
                self.assertEqual(result.simulated_duty_raw, 0)

    def test_communication_loss_and_abort(self):
        """Latch a zero intent on missing acquisition or operator abort."""
        self.reach_drive()
        self.assertEqual(self.trial.step(None, self.now + 1).state, TrialState.FAULT)
        self.trial = MotorTrial(self.hardware, self.calibration, self.control, self.actual)
        self.reach_drive()
        result = self.trial.step(None, self.now + 1, abort_requested=True)
        self.assertEqual((result.state, result.simulated_duty_raw, result.reason),
                         (TrialState.FAULT, 0, "Operator abort"))

    def test_gap(self):
        """Reject otherwise valid frames after a prolonged acquisition gap."""
        self.reach_drive()
        self.now += 300_000_000
        self.assertEqual(self.sample().state, TrialState.FAULT)

    def test_drive_duration(self):
        """Request release when the simulated drive duration expires."""
        self.reach_drive()
        for _ in range(10):
            decision = self.sample(delta=100, speed=1000, pwm=655, status=0x02000000)
        self.assertEqual((decision.state, decision.simulated_duty_raw), (TrialState.RELEASE, 0))

    def test_release_timeout(self):
        """Never declare coast or stationary when applied PWM remains nonzero."""
        self.reach_drive()
        self.sample(release=True)
        for _ in range(20):
            decision = self.sample(delta=100, speed=1000, pwm=100, status=0x02000000)
        self.assertEqual(decision.state, TrialState.FAULT)
        self.assertIn("Release timeout", decision.reason)

    def test_coast_timeout(self):
        """Do not declare standstill while encoder displacement persists."""
        self.reach_drive()
        self.sample(release=True)
        self.sample(delta=10, speed=100)
        self.assertEqual(self.sample(delta=10, speed=100).state, TrialState.COAST_CANDIDATE)
        for _ in range(50):
            decision = self.sample(delta=1, speed=0)
        self.assertEqual(decision.state, TrialState.FAULT)
        self.assertIn("Coast timeout", decision.reason)

    def test_lost_coast_indicators(self):
        """Fault if PWM resumes after a coast candidate is established."""
        self.reach_drive()
        self.sample(release=True)
        self.sample(delta=10, speed=100)
        self.sample(delta=10, speed=100)
        self.assertEqual(self.sample(pwm=10).state, TrialState.FAULT)

    def test_stationary_dwell_reset(self):
        """Restart the standstill timer after even one count of motion."""
        self.reach_drive()
        self.sample(release=True)
        self.sample()
        self.sample()
        self.sample()
        self.sample()
        self.assertEqual(self.sample(delta=1).state, TrialState.COAST_CANDIDATE)
        for _ in range(3):
            self.assertEqual(self.sample().state, TrialState.COAST_CANDIDATE)
        self.assertEqual(self.sample().state, TrialState.COMPLETE)


if __name__ == "__main__":
    unittest.main()
