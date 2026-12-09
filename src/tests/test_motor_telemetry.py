"""Offline tests for reported electrical values and encoder interval conversion."""

from dataclasses import replace
import unittest

from src.config_loader import load_config
from src.motor_telemetry import MotorTelemetry
from src.roboclaw_interface import MotorFrame


class MotorTelemetryTests(unittest.TestCase):
    """Exercise conversion without accessing motor hardware."""

    def setUp(self):
        """Prepare nominal calibration and two synthetic 10 ms frames."""
        self.hardware = load_config("hardware")
        self.calibration = load_config("calibration")
        self.calibration["motor"]["counts_per_revolution"] = None
        self.telemetry = MotorTelemetry(self.hardware, self.calibration)
        self.first = MotorFrame(100, 128, 0, 1, (0, 0), (0, 0), 242,
                                0x03000000, 0, 1000, {"ReadEncM1": (0, 1000)})
        self.second = replace(self.first, encoder_count_raw=120,
                              host_start_ns=10_000_000, host_end_ns=10_001_000,
                              transaction_windows_ns={"ReadEncM1": (10_000_000, 10_001_000)})

    def test_electrical_units(self):
        """Retain signed current and report voltage in SI-derived units."""
        value = self.telemetry.convert(replace(self.first, current_ca=(-65, 12)))
        self.assertEqual(value.current_a, (-0.65, 0.12))
        self.assertEqual(value.bus_voltage_v, 24.2)
        self.assertIsNone(value.encoder_delta_rpm)
        self.assertFalse(value.cpr_calibrated)

    def test_encoder_velocity(self):
        """Convert positive, negative and zero displacement with nominal CPR."""
        for count, expected in ((120, 60), (80, -60), (100, 0)):
            with self.subTest(count=count):
                result = self.telemetry.convert(replace(self.second, encoder_count_raw=count), self.first)
                self.assertAlmostEqual(result.encoder_interval_s, 0.01)
                self.assertAlmostEqual(result.encoder_delta_rpm, expected)

    def test_wrap(self):
        """Handle both directions of 32-bit encoder rollover."""
        for old, new, expected in ((2**32 - 2, 3, 5), (3, 2**32 - 2, -5), (-2, 3, 5)):
            with self.subTest(old=old, new=new):
                result = self.telemetry.convert(replace(self.second, encoder_count_raw=new),
                                                replace(self.first, encoder_count_raw=old))
                self.assertEqual(result.encoder_delta_counts, expected)

    def test_measured_cpr(self):
        """Prefer a verified encoder scale when it is available."""
        self.calibration["motor"]["counts_per_revolution"] = 1000
        result = MotorTelemetry(self.hardware, self.calibration).convert(self.second, self.first)
        self.assertTrue(result.cpr_calibrated)
        self.assertEqual(result.counts_per_revolution, 1000)
        self.assertAlmostEqual(result.encoder_delta_rpm, 120)

    def test_invalid_intervals(self):
        """Reject reversed timestamps, overlapping reads and excessive gaps."""
        for window in ((0, 1000), (10000, 5000), (1_000_000_000, 1_000_001_000)):
            with self.subTest(window=window), self.assertRaises(ValueError):
                self.telemetry.convert(replace(self.second, transaction_windows_ns={"ReadEncM1": window}), self.first)

    def test_invalid_encoder(self):
        """Reject out-of-range register values and ambiguous half-range jumps."""
        for count in (2**32, -(2**31)-1, 100 + 2**31):
            with self.subTest(count=count), self.assertRaises(ValueError):
                self.telemetry.convert(replace(self.second, encoder_count_raw=count), self.first)


if __name__ == "__main__":
    unittest.main()
