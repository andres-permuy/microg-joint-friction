"""Offline tests for IMU conversions, stationary angle and capture statistics."""

from dataclasses import replace
import math
import unittest

from src.config_loader import load_config
from src.imu import Imu, summarize_imu
from src.teensy_interface import SensorFrame, UINT32_MAX


class ImuTests(unittest.TestCase):
    """Exercise physical units, explicit calibration and invalid data handling."""

    def setUp(self):
        """Prepare nominal settings and a synthetic valid sample."""
        self.hardware = load_config("hardware")
        self.calibration = load_config("calibration")
        # Synthetic tests must not depend on the apparatus's measured calibration.
        for key in self.calibration["imu"]:
            self.calibration["imu"][key] = None
        self.imu = Imu(self.hardware, self.calibration)
        self.frame = SensorFrame(0, 100, True, (100, -100, 0), (0, 0, 16384),
                                 (2000, -1, -1, -1, -1), 1000000, 2000000)

    def test_nominal_conversion(self):
        """Convert signed raw readings to physical units without claiming calibration."""
        value = self.imu.convert(self.frame)
        self.assertAlmostEqual(value.accel_g[2], 0.999424)
        self.assertAlmostEqual(value.gyro_deg_s[0], 0.875)
        self.assertAlmostEqual(value.gyro_deg_s[1], -0.875)
        self.assertAlmostEqual(value.accel_m_s2[2], 0.999424 * 9.80665)
        self.assertFalse(value.accel_bias_applied)
        self.assertFalse(value.gyro_bias_applied)

    def test_bias(self):
        """Subtract measured bias without mutating the original frame."""
        self.calibration["imu"]["gyroscope_bias_deg_s"] = [0.875, -0.875, 0]
        self.calibration["imu"]["accelerometer_bias_g"] = [0, 0, -0.000576]
        result = Imu(self.hardware, self.calibration).convert(self.frame)
        for value in result.gyro_deg_s:
            self.assertAlmostEqual(value, 0)
        self.assertAlmostEqual(result.accel_g[2], 1)
        self.assertTrue(result.gyro_bias_applied)
        self.assertTrue(result.accel_bias_applied)
        self.assertEqual(self.frame.gyro_raw, (100, -100, 0))

    def test_invalid(self):
        """Reject invalid sensor readings instead of treating zeros as measurements."""
        with self.assertRaises(ValueError):
            self.imu.convert(replace(self.frame, imu_valid=False))

    def test_angle(self):
        """Use the gravity sign convention for calibrated stationary orientations."""
        self.calibration["imu"]["accelerometer_bias_g"] = [0, 0, 0]
        for axis, angle in (([0, 0, -1], 0), ([1, 0, 0], 90), ([0, 0, 1], 180)):
            self.calibration["imu"]["shaft_axis_imu"] = axis
            imu = Imu(self.hardware, self.calibration)
            self.assertAlmostEqual(imu.shaft_angle_deg(imu.convert(self.frame)), angle)

    def test_unknown_angle(self):
        """Do not invent a shaft orientation without measured alignment and bias."""
        with self.assertRaises(ValueError):
            self.imu.shaft_angle_deg(self.imu.convert(self.frame))

    def test_fixture_orientation(self):
        """Use the vertical reference for continuous angles and latch recognition."""
        self.calibration["imu"]["fixture_zero_specific_force_g"] = [0, 0, -1]
        imu = Imu(self.hardware, self.calibration)
        # Synthetic upside-down mounting, including a value beyond 90 degrees.
        for angle, expected in ((0, 0), (30, 30), (60, 60), (91.4, 90), (45, None)):
            with self.subTest(angle=angle):
                radians = math.radians(angle)
                result = imu.estimate_fixture_orientation((-math.sin(radians), 0, -math.cos(radians)))
                self.assertAlmostEqual(result["estimated_fixture_angle_deg"], angle)
                self.assertEqual(result["matched_nominal_angle_deg"], expected)

    def test_fixture_bias_consistency(self):
        """Correct both the measured vector and reference using the same bias."""
        self.calibration["imu"]["fixture_zero_specific_force_g"] = [0.1, 0, -1]
        self.calibration["imu"]["accelerometer_bias_g"] = [0.1, 0, 0]
        imu = Imu(self.hardware, self.calibration)
        self.assertAlmostEqual(imu.estimate_fixture_orientation((0, 0, -1))["estimated_fixture_angle_deg"], 0)

    def test_fixture_invalid(self):
        """Reject missing reference and force values outside the configured range."""
        with self.assertRaises(ValueError):
            self.imu.estimate_fixture_orientation((0, 0, -1))
        self.calibration["imu"]["fixture_zero_specific_force_g"] = [0, 0, -1]
        imu = Imu(self.hardware, self.calibration)
        for vector in ((0, 0, 0), (0, 0, 2), (0, 0, float("nan")), (0, -1)):
            with self.assertRaises(ValueError):
                imu.estimate_fixture_orientation(vector)

    def test_fixture_summary(self):
        """Report orientation from a mean vector without asserting calibration accuracy."""
        self.calibration["imu"]["fixture_zero_specific_force_g"] = [0, 0, 1]
        imu = Imu(self.hardware, self.calibration)
        summary = summarize_imu([self.frame], imu)
        self.assertEqual(summary["fixture_orientation"]["matched_nominal_angle_deg"], 0)

    def test_summary(self):
        """Retain duplicate evidence, sequence wrap and actual host timing."""
        first = replace(self.frame, sequence=UINT32_MAX, device_time_us=UINT32_MAX)
        second = replace(self.frame, sequence=0, device_time_us=1, host_start_ns=11000000)
        summary = summarize_imu([first, second], self.imu)
        self.assertEqual(summary["host_poll_hz"], 100)
        self.assertEqual(summary["sequence_discontinuities"], 0)
        self.assertEqual(summary["device_timestamp_decreases"], 1)
        self.assertEqual(summary["identical_adjacent_raw_fraction"], 1)
        self.assertEqual(summary["gyro_deg_s"]["sample_std"], [0, 0, 0])

    def test_empty_and_invalid_summary(self):
        """Summarize incomplete runs without inventing valid statistics."""
        self.assertEqual(summarize_imu([], self.imu)["valid_frames"], 0)
        summary = summarize_imu([replace(self.frame, imu_valid=False)], self.imu)
        self.assertEqual(summary["invalid_frames"], 1)
        self.assertNotIn("accel_g", summary)


if __name__ == "__main__":
    unittest.main()
