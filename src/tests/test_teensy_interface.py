"""Offline tests for Teensy discovery, protocol, and sensor frame validation."""

from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.config_loader import load_config
from src.teensy_interface import TeensyInterface

SAMPLE = b"0,1234567,1,12,-5,3,180,42,16320,2048,-1,-1,-1,-1\n"


class TeensyTests(unittest.TestCase):
    """Use an in-memory fake serial connection; never access physical hardware."""

    def setUp(self):
        """Install mock PySerial modules and a deterministic port list."""
        self.hardware = load_config("hardware")
        self.connection = Mock()
        self.connection.write.side_effect = len
        self.connection.read_until.return_value = SAMPLE
        serial = ModuleType("serial")
        serial.Serial = Mock(return_value=self.connection)
        tools = ModuleType("serial.tools")
        tools.list_ports = Mock()
        tools.list_ports.comports.return_value = [
            SimpleNamespace(device="/dev/ttyACM0", vid=0x03EB, pid=0x2404),
            SimpleNamespace(device="/dev/ttyACM1", vid=0x16C0, pid=0x0483),
        ]
        self.serial = serial
        self.ports = tools.list_ports
        self.addCleanup(patch.stopall)
        patch.dict("sys.modules", {"serial": serial, "serial.tools": tools}).start()
        patch("src.teensy_interface.sleep").start()

    def test_discovery_and_protocol(self):
        """Find the Teensy rather than RoboClaw and verify three commands."""
        self.connection.read_until.side_effect = [b"PONG\r\n", b"TEENSY_OK\n", b"IMU_OK\n"]
        with TeensyInterface(self.hardware) as teensy:
            self.assertEqual(teensy.port, "/dev/ttyACM1")
            self.assertEqual(teensy.check_protocol()["IMU_STATUS"], "IMU_OK")
        self.serial.Serial.assert_called_once_with(
            "/dev/ttyACM1", 115200, timeout=2.0, write_timeout=2.0, exclusive=True)
        self.connection.close.assert_called_once()

    def test_discovery_failure(self):
        """Reject missing or ambiguous USB identity without opening a port."""
        matching = self.ports.comports.return_value[1]
        for devices in ([], [matching, matching]):
            with self.subTest(devices=devices):
                self.ports.comports.return_value = devices
                with self.assertRaisesRegex(RuntimeError, "exactly one"), TeensyInterface(self.hardware):
                    self.fail("Unexpected connection")
        self.serial.Serial.assert_not_called()

    def test_sample(self):
        """Decode the exact 14-field format without discarding raw values."""
        with TeensyInterface(self.hardware) as teensy:
            frame = teensy.read_sample()
        self.assertEqual((frame.sequence, frame.device_time_us), (0, 1234567))
        self.assertTrue(frame.imu_valid)
        self.assertEqual(frame.gyro_raw, (12, -5, 3))
        self.assertEqual(frame.accel_raw, (180, 42, 16320))
        self.assertEqual(frame.thermistor_adc, (2048, -1, -1, -1, -1))
        self.assertLessEqual(frame.host_start_ns, frame.host_end_ns)
        self.connection.write.assert_called_once_with(b"SAMPLE\n")

    def test_invalid_imu_flag_preserved(self):
        """Preserve a valid protocol frame containing an invalid IMU reading."""
        self.connection.read_until.return_value = b"1,2,0,0,0,0,0,0,0,2000,-1,-1,-1,-1\n"
        with TeensyInterface(self.hardware) as teensy:
            self.assertFalse(teensy.read_sample().imu_valid)

    def test_uint32_boundary(self):
        """Accept the unsigned device counter maximum without signed overflow."""
        self.connection.read_until.return_value = SAMPLE.replace(b"0,1234567,", b"4294967295,4294967295,")
        with TeensyInterface(self.hardware) as teensy:
            frame = teensy.read_sample()
        self.assertEqual((frame.sequence, frame.device_time_us), (4294967295, 4294967295))

    def test_protocol_mismatch(self):
        """Reject starter firmware even if PING and STATUS succeed."""
        self.connection.read_until.side_effect = [b"PONG\n", b"TEENSY_OK\n", b"UNKNOWN_COMMAND\n"]
        with self.assertRaisesRegex(RuntimeError, "IMU_STATUS"), TeensyInterface(self.hardware) as teensy:
            teensy.check_protocol()
        self.connection.close.assert_called_once()

    def test_bad_frames(self):
        """Reject malformed, out-of-range, partial, and incompatible frames."""
        cases = (b"", b"UNKNOWN_COMMAND\n", SAMPLE[:-1], b"\xff\n",
                 SAMPLE.replace(b"2048", b"4096"), SAMPLE.replace(b"2048", b"-1"),
                 SAMPLE.replace(b"12,-5", b"32768,-5"),
                 SAMPLE.replace(b",1,12,", b",2,12,"),
                 SAMPLE.replace(b"0,1234567", b"-1,1234567"),
                 SAMPLE.replace(b"-1,-1,-1,-1", b"-1,-1,-1,100"),
                 b"x" * 256)
        for raw in cases:
            with self.subTest(raw=raw):
                self.connection.read_until.return_value = raw
                with self.assertRaises(RuntimeError), TeensyInterface(self.hardware) as teensy:
                    teensy.read_sample()
        self.assertEqual(self.connection.close.call_count, len(cases))

    def test_short_write(self):
        """Close on incomplete command writes instead of accepting stale replies."""
        self.connection.write.side_effect = None
        self.connection.write.return_value = 1
        with self.assertRaisesRegex(RuntimeError, "Incomplete serial write"), TeensyInterface(self.hardware) as teensy:
            teensy.read_sample()
        self.connection.read_until.assert_not_called()
        self.connection.close.assert_called_once()

    def test_cleanup(self):
        """Close on context exceptions and reject requests outside a connection."""
        teensy = TeensyInterface(self.hardware)
        with self.assertRaises(ValueError), teensy:
            raise ValueError("test exception")
        teensy.close()
        self.connection.close.assert_called_once()
        with self.assertRaisesRegex(RuntimeError, "not open"):
            teensy.read_sample()
