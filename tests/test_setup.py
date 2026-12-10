"""Offline coverage of the setup diagnostic's device access and sample checks."""
from contextlib import redirect_stdout
from io import StringIO
import unittest
from unittest.mock import call, patch

from acquisition import check_devices
from src.teensy_interface import SensorFrame, UINT32_MAX


def sample(index):
    return SensorFrame(index & UINT32_MAX, (index * 1000) & UINT32_MAX, True,
                       (0, 0, 0), (0, 0, 16384), (2048, -1, -1, -1, -1), 0, 1)


class SetupCheckTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(StringIO()))
        self.enterContext(patch.object(check_devices, 'sleep'))
        self.lock = self.enterContext(patch.object(check_devices.socket, 'socket')).return_value.__enter__.return_value
        teensy_factory = self.enterContext(patch.object(check_devices, 'TeensyInterface'))
        self.teensy = teensy_factory.return_value.__enter__.return_value
        self.controller_factory = self.enterContext(patch.object(check_devices, 'RoboClawInterface'))
        self.controller = self.controller_factory.return_value.__enter__.return_value
        self.settings = {'expected_firmware': 'USB Roboclaw 2x7A v4.4.9'}
        self.controller.read_configuration.return_value = self.settings
        self.teensy.read_sample.side_effect = [sample(i) for i in range(UINT32_MAX-1, UINT32_MAX+4)]

    def test_full_check_only_reads_configuration_on_controller(self):
        check_devices.check()
        self.lock.bind.assert_called_once_with(check_devices.DEVICE_LOCK)
        self.teensy.check_protocol.assert_called_once_with()
        self.assertEqual(self.teensy.read_sample.call_count, 5)
        self.assertEqual(self.controller.method_calls,
                         [call.read_configuration(), call.require_configuration(self.settings)])

    def test_sensor_only_check_leaves_controller_closed(self):
        check_devices.check(teensy_only=True)
        self.controller_factory.assert_not_called()

    def test_duplicate_sample_fails_before_controller_access(self):
        self.teensy.read_sample.side_effect = [sample(0), sample(0)]
        with self.assertRaisesRegex(ValueError, 'sequence'):
            check_devices.check()
        self.controller_factory.assert_not_called()
