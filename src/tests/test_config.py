"""Offline tests for configuration parsing and validation."""

import copy
import os
import tempfile
import unittest
from pathlib import Path

import yaml

from src.config_loader import ConfigError, load_config, validate_config


class ConfigTests(unittest.TestCase):
    """Verify valid configurations and rejection of unsafe or malformed inputs."""

    def setUp(self):
        """Load independent copies of the project's real configuration files."""
        # Start each test with the same checked-in configuration baseline.
        self.hardware = load_config("hardware")
        self.testing = load_config("testing")
        self.calibration = load_config("calibration")

    def test_valid_configs(self):
        """Accept all three checked-in YAML files and preserve expected types."""
        # Confirm parsed protocol values and the explicit no-motion policy.
        self.assertIsInstance(self.hardware["roboclaw"]["address"], int)
        self.assertEqual(self.hardware["roboclaw"]["expected_idle_status"], 0x03000000)
        self.assertFalse(self.hardware["safety"]["allow_motor_motion"])
        self.assertGreater(self.testing["acquisition"]["motor_frequency_hz"], 0)

    def test_uncalibrated_values(self):
        """Preserve unknown calibration values rather than substituting defaults."""
        # Test null handling even after the checked-in calibration has been populated.
        for section in self.calibration.values():
            for key in section:
                section[key] = None
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "calibration.yaml"
            path.write_text(yaml.safe_dump(self.calibration), encoding="utf-8")
            self.assertEqual(load_config("calibration", path.parent), self.calibration)

    def test_valid_calibration(self):
        """Accept representative calibrated values without modifying real files."""
        # Use synthetic test data, not a physical calibration result.
        self.calibration["motor"]["current_gain"] = -1.0
        self.calibration["imu"]["shaft_axis_imu"] = [0, 0, 1]
        validate_config("calibration", self.calibration)

    def test_independent_working_directory(self):
        """Resolve the default config directory independently of the shell cwd."""
        # Change cwd temporarily and restore it even if a test fails.
        original = Path.cwd()
        with tempfile.TemporaryDirectory() as directory:
            try:
                os.chdir(directory)
                self.assertEqual(load_config("hardware"), self.hardware)
            finally:
                os.chdir(original)

    def test_missing_file(self):
        """Report an absent file with its path."""
        # Use an empty temporary directory to avoid modifying project files.
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ConfigError, "hardware.yaml"):
                load_config("hardware", Path(directory))

    def test_unknown_configuration(self):
        """Reject unsupported configuration names and path traversal."""
        # Only the registered names are accepted by the loader.
        for name in ("experiment", "../hardware"):
            with self.subTest(name=name), self.assertRaises(ConfigError):
                load_config(name)

    def test_bad_yaml(self):
        """Reject malformed YAML, duplicate keys, and unsafe object tags."""
        # Write invalid input into an isolated temporary configuration directory.
        cases = ("hardware: [", "a: 1\na: 2\n", "!!python/object:builtins.object {}",
                 "", "[]", "1: value\n")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hardware.yaml"
            for content in cases:
                with self.subTest(content=content):
                    path.write_text(content, encoding="utf-8")
                    with self.assertRaises(ConfigError):
                        load_config("hardware", path.parent)

    def test_missing_and_unknown_fields(self):
        """Reject absent required keys and misspelled or unexpected fields."""
        # Modify in-memory copies rather than the checked-in YAML files.
        missing = copy.deepcopy(self.hardware)
        del missing["roboclaw"]["port"]
        unknown = copy.deepcopy(self.hardware)
        unknown["roboclaw"]["baudrate"] = 38400
        for data in (missing, unknown):
            with self.assertRaises(ConfigError):
                validate_config("hardware", data)

    def test_invalid_hardware_parameters(self):
        """Reject invalid types, nonfinite numbers, and incompatible hardware fields."""
        # Exercise each invalid setting independently of the others.
        cases = (
            ("roboclaw", "address", True), ("roboclaw", "address", 127),
            ("roboclaw", "motor_channel", 2), ("roboclaw", "port", "ttyACM0"),
            ("roboclaw", "expected_m1_current_limits_ca", [178]),
            ("roboclaw", "expected_pin_functions", [0, 0, True, 0, 0]),
            ("roboclaw", "expected_pwm_idle", [0.0, 0, 1.0, False]),
            ("roboclaw", "expected_idle_status", -1),
            ("teensy", "usb_vid", 65536), ("teensy", "serial_timeout_s", 0),
            ("motor", "nominal_counts_per_revolution", 0),
            ("imu", "configured_odr_hz", float("nan")),
            ("fixture", "nominal_angles_deg", [0, 30, 30, 90]),
            ("fixture", "nominal_angles_deg", [0, True, 90]),
            ("fixture", "match_tolerance_deg", 15),
            ("fixture", "min_specific_force_g", 1.1),
            ("thermistor", "adc_resolution_bits", 10),
            ("thermistor", "fixed_resistance_ohm", -10),
        )
        for section, key, value in cases:
            with self.subTest(section=section, key=key, value=value):
                data = copy.deepcopy(self.hardware)
                data[section][key] = value
                with self.assertRaises(ConfigError):
                    validate_config("hardware", data)

    def test_invalid_safety_parameters(self):
        """Reject motion authorization and inconsistent software guard values."""
        # Test software bounds without communicating with the controller.
        cases = (("allow_motor_motion", True), ("motor_current_limit_a", 2.0),
                 ("regen_current_limit_a", 2.0), ("max_bus_voltage_v", 25.0),
                 ("min_bus_voltage_v", 24.4), ("min_bus_voltage_v", 20.0),
                 ("idle_current_tolerance_a", 2.0), ("max_telemetry_gap_s", -1))
        for key, value in cases:
            with self.subTest(key=key, value=value):
                data = copy.deepcopy(self.hardware)
                data["safety"][key] = value
                with self.assertRaises(ConfigError):
                    validate_config("hardware", data)

    def test_invalid_testing_parameters(self):
        """Reject invalid acquisition frequencies, test duration, and frame count."""
        # Check the temperature stream cannot exceed the combined sensor poll rate.
        cases = (("acquisition", "motor_frequency_hz", 0),
                 ("acquisition", "temperature_frequency_hz", 101),
                 ("tests", "duration_s", float("inf")),
                 ("tests", "benchmark_frames", 0))
        for section, key, value in cases:
            with self.subTest(key=key, value=value):
                data = copy.deepcopy(self.testing)
                data[section][key] = value
                with self.assertRaises(ConfigError):
                    validate_config("testing", data)

    def test_invalid_calibration_parameters(self):
        """Reject invalid calibration factors and malformed IMU vectors."""
        # Synthetic invalid calibration must fail without falling back to nominal values.
        cases = (("motor", "current_gain", 0), ("motor", "counts_per_revolution", -1),
                 ("imu", "shaft_axis_imu", [0, 0, 0]),
                 ("imu", "fixture_zero_specific_force_g", [0, 0, 0]),
                 ("imu", "fixture_zero_specific_force_g", [1, 2]),
                 ("imu", "gyroscope_bias_deg_s", [1, 2]),
                 ("imu", "accelerometer_bias_g", [1, False, 0]),
                 ("imu", "gyroscope_bias_deg_s", [0, 0, float("nan")]),
                 ("thermistor", "fixed_resistance_ohm", -100))
        for section, key, value in cases:
            with self.subTest(key=key, value=value):
                data = copy.deepcopy(self.calibration)
                data[section][key] = value
                with self.assertRaises(ConfigError):
                    validate_config("calibration", data)

    def test_explicit_config_directory(self):
        """Load a valid custom YAML file from an explicitly supplied directory."""
        # Verify the override is honored and does not modify the default configuration.
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "testing.yaml"
            self.testing["tests"]["duration_s"] = 5.0
            path.write_text(yaml.safe_dump(self.testing), encoding="utf-8")
            self.assertEqual(load_config("testing", path.parent), self.testing)


if __name__ == "__main__":
    unittest.main()
