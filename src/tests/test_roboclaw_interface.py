"""Offline RoboClaw interface tests using the observed SDK reply shapes."""

from dataclasses import replace
from types import ModuleType
import unittest
from unittest.mock import Mock, patch

from src.config_loader import load_config
from src.roboclaw_interface import RoboClawInterface


class RoboClawTests(unittest.TestCase):
    """Exercise communication, raw data preservation, and idle checks."""

    def setUp(self):
        """Install a mock SDK with no physical-device access."""
        self.hardware = load_config("hardware")
        self.client = Mock()
        self.client.Open.return_value = True
        # Reproduce the actual Pi readbacks, including mixed success flag types.
        replies = {
            "ReadVersion": (True, "USB Roboclaw 2x7A v4.4.9\n"),
            "ReadM1MaxCurrent": (1, 178, 199),
            "ReadMinMaxMainVoltages": (1, 207, 244, 0),
            "GetPWMIdle": (True, 0.0, False, 1.0, False),
            "GetTimeout": (True, 1.0),
            "ReadEncoderModes": (1, 0, 0),
            "ReadPinFunctions": (1, 0, 0, 20, 0, 0),
            "ReadEncM1": (1, 0, 128),
            "ReadSpeedM1": (1, 0, 0),
            "ReadPWMs": (True, 0, 0),
            "ReadCurrents": (True, 0, 0),
            "ReadMainBatteryVoltage": (1, 242),
            "ReadError": (1, 0x03000000),
        }
        for name, reply in replies.items():
            getattr(self.client, name).return_value = reply
        sdk = ModuleType("basicmicro")
        sdk.Basicmicro = Mock(return_value=self.client)
        self.sdk = sdk
        self.addCleanup(patch.stopall)
        patch.dict("sys.modules", {"basicmicro": sdk}).start()

    def test_configuration(self):
        """Accept the verified baseline and strip the firmware newline."""
        with RoboClawInterface(self.hardware) as rc:
            actual = rc.read_configuration()
            rc.require_configuration(actual)
            self.assertEqual(actual["expected_pin_functions"], [0, 0, 20, 0, 0])
        self.client.close.assert_called_once()
        self.sdk.Basicmicro.assert_called_once_with(
            self.hardware["roboclaw"]["port"], self.hardware["roboclaw"]["baud_rate"])

    def test_configuration_mismatch(self):
        """Reject unexpected persistent configuration without rewriting it."""
        self.client.ReadMinMaxMainVoltages.return_value = (1, 206, 244, 0)
        with RoboClawInterface(self.hardware) as rc:
            with self.assertRaisesRegex(RuntimeError, "Configuration mismatch"):
                rc.require_configuration(rc.read_configuration())
        self.assertFalse(self.client.DutyM1.called)

    def test_idle_frame(self):
        """Read all six telemetry registers and retain their time windows."""
        with RoboClawInterface(self.hardware) as rc:
            frame = rc.read_frame()
            rc.require_idle(frame)
        self.assertEqual(frame.encoder_status_raw, 128)
        self.assertEqual(frame.bus_voltage_dv, 242)
        self.assertEqual(len(frame.transaction_windows_ns), 6)
        for start, end in frame.transaction_windows_ns.values():
            self.assertLessEqual(frame.host_start_ns, start)
            self.assertLessEqual(start, end)
            self.assertLessEqual(end, frame.host_end_ns)
        self.client.ReadEncM1.assert_called_once_with(128)
        self.assertFalse(self.client.DutyM1.called)

    def test_signed_and_status_data(self):
        """Preserve raw direction bytes and signed current without conversion."""
        self.client.ReadEncM1.return_value = (1, 4294967295, 128)
        self.client.ReadSpeedM1.return_value = (1, 20, 1)
        self.client.ReadCurrents.return_value = (1, -65, 0)
        with RoboClawInterface(self.hardware) as rc:
            frame = rc.read_frame()
        self.assertEqual(frame.encoder_count_raw, 4294967295)
        self.assertEqual((frame.speed_raw, frame.speed_status_raw), (20, 1))
        self.assertEqual(frame.current_ca, (-65, 0))

    def test_idle_rejections(self):
        """Reject unexpected status, motion, current, and bus voltage."""
        with RoboClawInterface(self.hardware) as rc:
            frame = rc.read_frame()
            for change in ({"status_raw": 0x23070000}, {"pwm_raw": (0, 1)},
                           {"speed_raw": 1}, {"current_ca": (-6, 0)},
                           {"current_ca": (0, 6)}, {"bus_voltage_dv": 216},
                           {"bus_voltage_dv": 245}):
                with self.subTest(change=change), self.assertRaises(RuntimeError):
                    rc.require_idle(replace(frame, **change))

    def test_failed_reads(self):
        """Reject failed, truncated, malformed, and exception-raising reads."""
        for response in ((False, 0, 0), (1, 0), None, (2, 0, 0), (1, "0", 0)):
            with self.subTest(response=response):
                self.client.ReadEncM1.return_value = response
                with self.assertRaises(RuntimeError), RoboClawInterface(self.hardware) as rc:
                    rc.read_frame()
        self.client.ReadEncM1.side_effect = OSError("disconnected")
        with self.assertRaisesRegex(RuntimeError, "ReadEncM1"), RoboClawInterface(self.hardware) as rc:
            rc.read_frame()

    def test_cleanup(self):
        """Release the connection after an exception and reject closed reads."""
        rc = RoboClawInterface(self.hardware)
        with self.assertRaises(ValueError), rc:
            raise ValueError("test exception")
        rc.close()
        self.client.close.assert_called_once()
        with self.assertRaisesRegex(RuntimeError, "not open"):
            rc.read_frame()

    def test_open_failure(self):
        """Release the SDK resource even if opening fails."""
        self.client.Open.return_value = False
        with self.assertRaises(RuntimeError), RoboClawInterface(self.hardware):
            self.fail("Unexpected open")
        self.client.close.assert_called_once()
