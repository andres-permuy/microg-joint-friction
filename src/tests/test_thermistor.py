"""Offline tests for the thermistor conversion and calibration behavior."""

from dataclasses import replace
import unittest

from src.config_loader import load_config
from src.teensy_interface import SensorFrame
from src.thermistor import Thermistor


class ThermistorTests(unittest.TestCase):
    """Verify the A0 divider model independently of hardware."""

    def setUp(self):
        """Prepare nominal settings and a synthetic midscale frame."""
        self.hardware = load_config("hardware")
        self.calibration = load_config("calibration")
        for key in self.calibration["thermistor"]:
            self.calibration["thermistor"][key] = None
        self.thermistor = Thermistor(self.hardware, self.calibration)
        self.frame = SensorFrame(0, 100, True, (0, 0, 0), (0, 0, 0),
                                 (2048, -1, -1, -1, -1), 1000, 2000)

    def test_midscale(self):
        """Confirm approximately 10 kOhm and 25 C at ADC midscale."""
        reading = self.thermistor.convert(self.frame)
        self.assertAlmostEqual(reading.resistance_ohm, 10000 * 2048 / 2047)
        self.assertAlmostEqual(reading.temperature_c, 25, delta=0.02)
        self.assertFalse(reading.fixed_resistance_calibrated)
        self.assertFalse(reading.temperature_offset_applied)

    def test_heating_direction(self):
        """Lower counts indicate lower resistance and higher temperature."""
        cold = self.thermistor.convert(replace(self.frame, thermistor_adc=(2500, -1, -1, -1, -1)))
        warm = self.thermistor.convert(replace(self.frame, thermistor_adc=(1500, -1, -1, -1, -1)))
        self.assertLess(warm.resistance_ohm, cold.resistance_ohm)
        self.assertGreater(warm.temperature_c, cold.temperature_c)

    def test_rails_and_invalid_counts(self):
        """Reject rail readings, placeholders, and invalid numeric types."""
        for adc in (0, 4095, -1, 4096, True, 2048.0):
            with self.subTest(adc=adc), self.assertRaises(ValueError):
                self.thermistor.convert(replace(self.frame, thermistor_adc=(adc, -1, -1, -1, -1)))

    def test_fixed_resistor(self):
        """Use a measured fixed resistance in preference to its nominal value."""
        self.calibration["thermistor"]["fixed_resistance_ohm"] = 9900
        reading = Thermistor(self.hardware, self.calibration).convert(self.frame)
        self.assertAlmostEqual(reading.resistance_ohm, 9900 * 2048 / 2047)
        self.assertTrue(reading.fixed_resistance_calibrated)
        self.assertFalse(reading.temperature_offset_applied)

    def test_offset(self):
        """Add the configured reference-minus-model temperature correction."""
        nominal = self.thermistor.convert(self.frame)
        self.calibration["thermistor"]["temperature_offset_c"] = -1.5
        corrected = Thermistor(self.hardware, self.calibration).convert(self.frame)
        self.assertAlmostEqual(corrected.temperature_c, nominal.temperature_c - 1.5)
        self.assertTrue(corrected.temperature_offset_applied)
        self.assertEqual(corrected.resistance_ohm, nominal.resistance_ohm)

    def test_imu_independence(self):
        """An invalid IMU flag does not itself invalidate the thermistor ADC."""
        self.assertEqual(self.thermistor.convert(self.frame),
                         self.thermistor.convert(replace(self.frame, imu_valid=False)))

    def test_nonphysical_model(self):
        """Reject a correction that implies a temperature below absolute zero."""
        self.calibration["thermistor"]["temperature_offset_c"] = -400
        with self.assertRaises(ValueError):
            Thermistor(self.hardware, self.calibration).convert(self.frame)


if __name__ == "__main__":
    unittest.main()
