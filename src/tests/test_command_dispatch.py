"""Exercise the command lifecycle with synthetic telemetry and a mock transport."""

import unittest
from unittest.mock import Mock, patch

from src.command_dispatch import SimulatedCommandSession
from src.config_loader import ConfigError, load_config, validate_config
from src.motor_control import MotorTrial, TrialState
from src.roboclaw_interface import MotorFrame


class CommandDispatchTests(unittest.TestCase):
    """Verify mock acknowledgements, refresh, release and latched failures."""

    def setUp(self):
        """Initialize a deterministic clock and prevent physical device connections."""
        self.hardware = load_config("hardware")
        self.calibration = load_config("calibration")
        self.control = load_config("control")
        self.actual = {k: v for k, v in self.hardware["roboclaw"].items()
                       if k.startswith("expected_") and k != "expected_idle_status"}
        self.now = 1_000_000_000
        self.count = 0
        self.send = Mock(return_value=True)
        guard = patch("src.roboclaw_interface.RoboClawInterface.__enter__",
                      side_effect=AssertionError("No physical hardware"))
        guard.start()
        self.addCleanup(guard.stop)
        trial = MotorTrial(self.hardware, self.calibration, self.control, self.actual)
        self.session = SimulatedCommandSession(trial, self.control, self.send, lambda: self.now)

    def sample(self, *, dt=0.05, delta=0, speed=0, pwm=0, release=False):
        """Advance the clock and deliver one synthetic frame.

        Args:
            dt: Elapsed synthetic seconds.
            delta: Encoder displacement.
            speed: Controller counts per second.
            pwm: Reported applied PWM.
            release: Request normal release.

        Returns:
            The session decision.
        """
        self.now += round(dt * 1e9)
        self.count = (self.count + delta) % 2**32
        start = self.now - 2_000_000
        frame = MotorFrame(self.count, 128, speed, 0 if speed else 1, (pwm, 0),
                           (0, 0), 242, 0x02000000 if pwm else 0x03000000,
                           start, self.now, {"ReadEncM1": (start, start + 300_000)})
        return self.session.step(frame, release_requested=release)

    def drive(self):
        """Complete preflight and return the first drive decision."""
        for _ in range(10):
            decision = self.sample()
            if decision.state != TrialState.PREFLIGHT:
                return decision
        self.fail("Preflight did not terminate")

    def test_preflight_and_refresh(self):
        """Do not write during preflight; refresh at the configured interval."""
        self.assertEqual(self.sample().state, TrialState.PREFLIGHT)
        self.send.assert_not_called()
        self.assertEqual(self.drive().state, TrialState.DRIVE)
        self.send.assert_called_once_with(655)
        self.sample(delta=50, speed=1000, pwm=655)
        self.assertEqual(self.send.call_count, 1)
        self.sample(delta=50, speed=1000, pwm=655)
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(self.session.events[-1].duty_raw, 655)

    def test_release_and_standstill(self):
        """A zero acknowledgement is separate from zero PWM and standstill."""
        self.drive()
        self.assertEqual(self.sample(pwm=655, release=True).state, TrialState.RELEASE)
        self.assertEqual(self.session.events[-1].duty_raw, 0)
        self.assertTrue(self.session.events[-1].acknowledged)
        self.assertEqual(self.sample(pwm=100).state, TrialState.RELEASE)
        for _ in range(20):
            decision = self.sample()
            if decision.state == TrialState.COMPLETE:
                break
        self.assertEqual(decision.state, TrialState.COMPLETE)
        self.assertEqual([e.duty_raw for e in self.session.events], [655, 0])
        self.sample()
        self.assertEqual(self.send.call_count, 2)

    def test_negative_ack(self):
        """A rejected drive attempts one fallback zero and prevents rearming."""
        self.send.side_effect = [False, True]
        result = self.drive()
        self.assertEqual(result.state, TrialState.FAULT)
        self.assertEqual([e.duty_raw for e in self.session.events], [655, 0])
        self.assertFalse(self.session.events[0].acknowledged)
        self.assertTrue(self.session.events[1].acknowledged)
        self.assertEqual(self.sample(), result)
        self.assertEqual(self.send.call_count, 2)

    def test_failed_release_and_fallback(self):
        """Record both failed zero attempts without claiming standstill."""
        self.drive()
        self.send.side_effect = [False, OSError("lost link")]
        result = self.sample(pwm=655, release=True)
        self.assertEqual(result.state, TrialState.FAULT)
        self.assertIn("fallback zero unacknowledged", result.reason)
        self.assertEqual([e.duty_raw for e in self.session.events], [655, 0, 0])
        self.assertEqual(self.sample(), result)
        self.assertEqual(self.send.call_count, 3)

    def test_late_ack(self):
        """A late successful response faults; it does not count as timely."""
        def delayed(duty):
            """Delay only the nonzero mock request."""
            if duty:
                self.now += 60_000_000
            return True
        self.send.side_effect = delayed
        result = self.drive()
        self.assertEqual(result.state, TrialState.FAULT)
        self.assertTrue(self.session.events[0].acknowledged)
        self.assertFalse(self.session.events[0].within_budget)
        self.assertEqual(self.session.events[-1].duty_raw, 0)

    def test_missing_frame(self):
        """Missing telemetry latches zero intent and prevents further commands."""
        self.drive()
        result = self.session.step(None)
        self.assertEqual(result.state, TrialState.FAULT)
        self.assertEqual(self.session.events[-1].duty_raw, 0)
        self.assertEqual(self.session.step(None, abort_requested=True), result)
        self.assertEqual(self.send.call_count, 2)

    def test_operator_abort(self):
        """An explicit abort during drive takes precedence over telemetry."""
        self.drive()
        result = self.session.step(None, abort_requested=True)
        self.assertEqual(result.state, TrialState.FAULT)
        self.assertIn("Operator abort", result.reason)
        self.assertEqual([e.duty_raw for e in self.session.events], [655, 0])

    def test_trial_exception(self):
        """An unexpected evaluation error still triggers a mock zero attempt."""
        self.drive()
        with patch.object(self.session.trial, "step", side_effect=RuntimeError("bad frame")):
            result = self.sample()
        self.assertEqual(result.state, TrialState.FAULT)
        self.assertIn("bad frame", result.reason)
        self.assertEqual([e.duty_raw for e in self.session.events], [655, 0])

    def test_interrupted_write(self):
        """Preserve interrupt evidence and attempt the mock fallback zero."""
        self.send.side_effect = [KeyboardInterrupt(), True]
        self.assertEqual(self.drive().state, TrialState.FAULT)
        self.assertIn("KeyboardInterrupt", self.session.events[0].reason)
        self.assertEqual(self.session.events[-1].duty_raw, 0)

    def test_invalid_config(self):
        """Reject acknowledgement budgets at or above the refresh interval."""
        self.control["command_dispatch"]["acknowledgement_budget_s"] = 0.1
        with self.assertRaises(ConfigError):
            validate_config("control", self.control)


if __name__ == "__main__":
    unittest.main()
