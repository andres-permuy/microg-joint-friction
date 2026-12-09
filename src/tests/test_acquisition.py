"""Offline tests for read-only combined acquisition and scheduled logging."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import csv
import unittest
from unittest.mock import Mock

from src.acquisition import CombinedAcquisition, run_scheduled
from src.config_loader import load_config
from src.roboclaw_interface import MotorFrame, RoboClawInterface
from src.teensy_interface import SensorFrame
from src.tests.check_combined import summarize, write_csv


class AcquisitionTests(unittest.TestCase):
    """Test the existing read-only interfaces with synthetic replies."""

    def setUp(self):
        self.hardware = load_config("hardware")
        self.calibration = load_config("calibration")
        self.motor = Mock(spec=RoboClawInterface)
        self.motor.require_idle.side_effect = RoboClawInterface(self.hardware).require_idle
        self.teensy = Mock()
        self.first = MotorFrame(2**32 - 2, 130, 0, 1, (0, 0), (0, 0), 242,
                                0x03000000, 0, 2_000_000, {"ReadEncM1": (0, 500_000)})
        self.second = replace(self.first, host_start_ns=10_000_000, host_end_ns=12_000_000,
                              transaction_windows_ns={"ReadEncM1": (10_000_000, 10_500_000)})
        self.sensor = SensorFrame(2**32 - 1, 2**32 - 5000, True, (0, 0, 0), (0, 0, -16384),
                                  (2000, -1, -1, -1, -1), 2_000_000, 7_000_000)
        self.next_sensor = replace(self.sensor, sequence=0, device_time_us=5000,
                                   host_start_ns=12_000_000, host_end_ns=17_000_000)
        self.motor.read_frame.side_effect = [self.first, self.second]
        self.teensy.read_sample.side_effect = [self.sensor, self.next_sensor]
        self.acq = CombinedAcquisition(self.hardware, self.calibration, self.motor, self.teensy)

    def test_capture_and_wrap(self):
        """Preserve raw values, time skew and both device counter rollovers."""
        first = self.acq.capture(0, 0)
        second = self.acq.capture(1, 10_000_000)
        self.assertTrue(first["accepted"] and second["accepted"])
        self.assertEqual(first["motor_raw"]["encoder_count_raw"], 2**32 - 2)
        self.assertIsNone(first["motor"]["encoder_delta_rpm"])
        self.assertEqual(second["motor"]["encoder_delta_rpm"], 0)
        self.assertEqual(second["timing"]["device_elapsed_us"], 10_000)
        self.assertAlmostEqual(second["timing"]["host_midpoint_skew_ms"], 4.25)
        self.assertTrue(second["timing"]["identical_adjacent_imu_raw"])
        self.assertEqual(first["motor"]["bus_voltage_v"], 24.2)
        self.assertFalse(first["motor"]["cpr_calibrated"])
        self.assertTrue(24 < first["thermistor"]["temperature_c"] < 28)

    def test_motor_fault(self):
        """Keep raw unexpected output and do not proceed with a sensor request."""
        self.motor.read_frame.side_effect = [replace(self.first, pwm_raw=(1, 0))]
        row = self.acq.capture(0, 0)
        self.assertFalse(row["accepted"])
        self.assertEqual(row["motor_raw"]["pwm_raw"], (1, 0))
        self.teensy.read_sample.assert_not_called()
        with self.assertRaises(RuntimeError):
            self.acq.capture(1, 10_000_000)

    def test_encoder_motion(self):
        """Reject changing encoder position despite zero controller speed."""
        self.motor.read_frame.side_effect = [self.first, replace(self.second, encoder_count_raw=0)]
        self.assertTrue(self.acq.capture(0, 0)["accepted"])
        row = self.acq.capture(1, 10_000_000)
        self.assertFalse(row["accepted"])
        self.assertEqual(row["motor"]["encoder_delta_counts"], 2)

    def test_sensor_failure(self):
        """Retain the motor frame when the second USB transaction fails."""
        self.teensy.read_sample.side_effect = RuntimeError("USB disconnected")
        row = self.acq.capture(0, 0)
        self.assertFalse(row["accepted"])
        self.assertIsNotNone(row["motor_raw"])
        self.assertIn("teensy", row["errors"])

    def test_independent_validity(self):
        """Preserve the independent conversion when IMU or thermistor fails."""
        for sensor, valid_key, invalid_key in ((replace(self.sensor, imu_valid=False), "thermistor", "imu"),
                (replace(self.sensor, thermistor_adc=(0, -1, -1, -1, -1)), "imu", "thermistor")):
            with self.subTest(invalid_key=invalid_key):
                self.motor.read_frame.side_effect = [self.first]
                self.teensy.read_sample.side_effect = [sensor]
                acq = CombinedAcquisition(self.hardware, self.calibration, self.motor, self.teensy)
                row = acq.capture(0, 0)
                self.assertFalse(row["accepted"])
                self.assertIn(invalid_key, row["errors"])
                self.assertIsNotNone(row[valid_key])
                self.assertIsNotNone(row["teensy_raw"])

    def test_sequence_timestamp(self):
        """Reject skipped requests or a backward device clock."""
        for sensor in (replace(self.next_sensor, sequence=1),
                       replace(self.next_sensor, device_time_us=self.sensor.device_time_us - 1)):
            with self.subTest(sensor=sensor):
                self.motor.read_frame.side_effect = [self.first, self.second]
                self.teensy.read_sample.side_effect = [self.sensor, sensor]
                acq = CombinedAcquisition(self.hardware, self.calibration, self.motor, self.teensy)
                self.assertTrue(acq.capture(0, 0)["accepted"])
                self.assertFalse(acq.capture(1, 10_000_000)["accepted"])

    def test_csv_summary(self):
        """Export raw values and derived data without inventing calibrated torque."""
        rows = [self.acq.capture(0, 0), self.acq.capture(1, 10_000_000)]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "frames.csv"
            write_csv(rows, path)
            with path.open() as handle:
                exported = list(csv.DictReader(handle))
        self.assertEqual(exported[0]["teensy_raw.thermistor_adc.1"], "-1")
        self.assertEqual(exported[1]["motor.encoder_delta_counts"], "0")
        self.assertNotIn("torque", exported[1])
        summary = summarize(rows, self.acq.imu, 10_000_000)
        self.assertEqual(summary["accepted_frames"], 2)
        self.assertEqual(summary["identical_adjacent_imu_raw_fraction"], 1)

    def test_scheduler(self):
        """Skip overdue slots without generating a catch-up burst."""
        now = [0]
        rows = []
        def clock():
            return now[0]
        def wait(seconds):
            now[0] += round(seconds * 1e9)
        def capture(slot, deadline):
            row = {"slot": slot, "scheduled_ns": deadline, "accepted": True}
            now[0] += 25_000_000 if slot == 0 else 2_000_000
            return row
        result = run_scheduled(capture, rows.append, 100, .05, clock, wait)
        self.assertEqual([row["slot"] for row in rows], [0, 2, 3, 4])
        self.assertEqual(result["missed_slots"], 1)
        self.assertEqual(result["unattempted_slots"], 0)

    def test_scheduler_failure(self):
        """Persist rejected row and stop rather than continuing acquisition."""
        rows = []
        result = run_scheduled(lambda slot, deadline: {"accepted": False}, rows.append,
                               100, .05, lambda: 0, lambda _: None)
        self.assertTrue(result["failed"])
        self.assertEqual(result["unattempted_slots"], 4)
        self.assertEqual(len(rows), 1)

    def test_invalid_schedule(self):
        """Reject invalid rates and excessive diagnostic durations."""
        for rate, duration in ((0, 1), (200, 1), (100, 121), (float("nan"), 1)):
            with self.subTest(rate=rate, duration=duration), self.assertRaises(ValueError):
                run_scheduled(Mock(), Mock(), rate, duration)


if __name__ == "__main__":
    unittest.main()
