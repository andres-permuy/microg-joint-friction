"""Load and validate the experiment's YAML configuration files."""

import math
from pathlib import Path

import yaml


CONFIG_DIR = Path(__file__).resolve().parents[1] / "config"
NUMBER = (int, float)
OPTIONAL_NUMBER = (int, float, type(None))
OPTIONAL_VECTOR = (list, type(None))

# Define required keys and expected types separately from configuration values.
SCHEMAS = {
    "hardware": {
        "roboclaw": {
            "port": str, "address": int, "baud_rate": int,
            "expected_firmware": str, "motor_channel": int,
            "expected_m1_current_limits_ca": list,
            "expected_main_voltage_limits_dv": list,
            "expected_pwm_idle": list, "expected_timeout_s": NUMBER,
            "expected_encoder_modes": list, "expected_pin_functions": list,
            "expected_idle_status": int,
        },
        "motor": {
            "manufacturer": str, "model": str, "nominal_voltage_v": NUMBER,
            "nominal_current_a": NUMBER,
            "nominal_torque_constant_nm_per_a": NUMBER,
            "nominal_counts_per_revolution": int,
        },
        "teensy": {
            "usb_vid": int, "usb_pid": int, "baud_rate": int,
            "serial_timeout_s": NUMBER,
        },
        "imu": {
            "accelerometer_scale_g_per_count": NUMBER,
            "gyroscope_scale_deg_s_per_count": NUMBER, "configured_odr_hz": NUMBER,
        },
        "fixture": {
            "nominal_angles_deg": list, "match_tolerance_deg": NUMBER,
            "min_specific_force_g": NUMBER, "max_specific_force_g": NUMBER,
        },
        "thermistor": {
            "adc_resolution_bits": int, "nominal_resistance_ohm": NUMBER,
            "fixed_resistance_ohm": NUMBER, "nominal_temperature_c": NUMBER,
            "beta_k": NUMBER,
        },
        "safety": {
            "allow_motor_motion": bool, "motor_current_limit_a": NUMBER,
            "regen_current_limit_a": NUMBER, "min_bus_voltage_v": NUMBER,
            "max_bus_voltage_v": NUMBER, "idle_current_tolerance_a": NUMBER,
            "max_telemetry_gap_s": NUMBER,
        },
    },
    "testing": {
        "acquisition": {
            "motor_frequency_hz": NUMBER, "imu_frequency_hz": NUMBER,
            "temperature_frequency_hz": NUMBER, "display_frequency_hz": NUMBER,
        },
        "tests": {"duration_s": NUMBER, "benchmark_frames": int},
    },
    "analysis": {
        "stribeck": {
            "min_duration_s": NUMBER, "min_samples": int,
            "min_speed_span_rpm": NUMBER, "max_coulomb_rad_s2": NUMBER,
            "max_excess_rad_s2": NUMBER, "min_transition_rad_s": NUMBER,
            "max_transition_rad_s": NUMBER, "integration_step_s": NUMBER,
            "max_iterations": int, "min_relative_rmse_improvement": NUMBER,
        },
        "friction": {
            "nominal_rotor_inertia_kg_m2": NUMBER, "min_duration_s": NUMBER,
            "min_samples": int, "min_speed_span_rpm": NUMBER,
            "max_viscous_per_s": NUMBER,
        },
        "trajectory": {
            "window_s": NUMBER, "min_samples": int,
            "max_gap_s": NUMBER, "min_coverage_fraction": NUMBER,
            "min_rpm": NUMBER,
        },
    },
    "control": {
        "simulation": {
            "duty_raw": int, "max_pwm_raw": int, "max_rpm": NUMBER,
            "preflight_timeout_s": NUMBER, "drive_duration_s": NUMBER,
            "release_timeout_s": NUMBER, "coast_timeout_s": NUMBER,
            "freewheel_dwell_s": NUMBER, "stationary_dwell_s": NUMBER,
        },
        "steady_state": {
            "window_s": NUMBER, "confirmation_s": NUMBER, "measurement_s": NUMBER,
            "min_samples": int, "max_gap_s": NUMBER, "min_rpm": NUMBER,
            "abs_sd_rpm": NUMBER, "rel_sd_percent": NUMBER,
            "max_slope_rpm_s": NUMBER, "pwm_tolerance_raw": int,
        },
        "command_dispatch": {
            "refresh_interval_s": NUMBER, "acknowledgement_budget_s": NUMBER,
        },
        "rpm_targeting": {
            "historical_cpr": int, "calibration_points": list,
            "simulation_max_pwm_raw": int, "simulation_max_rpm": NUMBER,
            "simulation_drive_duration_s": NUMBER, "default_target_rpm": NUMBER,
            "target_abs_rpm": NUMBER, "target_rel_percent": NUMBER,
            "trim_gain_percent_per_rpm": NUMBER, "max_trim_percent": NUMBER,
            "speed_window_s": NUMBER, "trim_interval_s": NUMBER,
            "max_slope_rpm_s": NUMBER,
        },
    },
    "calibration": {
        "motor": {
            "counts_per_revolution": (int, type(None)),
            "current_offset_a": OPTIONAL_NUMBER, "current_gain": OPTIONAL_NUMBER,
            "torque_constant_nm_per_a": OPTIONAL_NUMBER,
            "flywheel_inertia_kg_m2": OPTIONAL_NUMBER,
        },
        "imu": {
            "accelerometer_bias_g": OPTIONAL_VECTOR,
            "gyroscope_bias_deg_s": OPTIONAL_VECTOR,
            "shaft_axis_imu": OPTIONAL_VECTOR,
            "fixture_zero_specific_force_g": OPTIONAL_VECTOR,
        },
        "thermistor": {
            "fixed_resistance_ohm": OPTIONAL_NUMBER,
            "temperature_offset_c": OPTIONAL_NUMBER,
        },
    },
}


class ConfigError(ValueError):
    """Indicate that a configuration cannot be safely interpreted."""


class UniqueKeyLoader(yaml.SafeLoader):
    """Reject duplicate YAML keys instead of silently overwriting values."""

    def construct_mapping(self, node, deep=False):
        """Construct a mapping after checking for duplicate keys.

        Args:
            node: PyYAML mapping node.
            deep: Whether to construct nested objects immediately.

        Returns:
            Dictionary with unique keys.
        """
        # Inspect each key before SafeLoader constructs the final dictionary.
        seen = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str):
                raise ConfigError("Configuration mapping keys must be strings")
            if key in seen:
                raise ConfigError(f"Duplicate YAML key: {key}")
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


def _validate_schema(data: dict, schema: dict, path: str) -> None:
    """Check required keys, unexpected keys, and field types recursively.

    Args:
        data: Parsed configuration mapping.
        schema: Required structure and allowed types.
        path: Dotted name used in diagnostic messages.
    """
    # Reject missing sections and unknown fields, including spelling mistakes.
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: expected a mapping")
    if any(not isinstance(key, str) for key in data):
        raise ConfigError(f"{path}: mapping keys must be strings")
    missing = schema.keys() - data.keys()
    unknown = data.keys() - schema.keys()
    if missing or unknown:
        raise ConfigError(f"{path}: missing={sorted(missing)}, unknown={sorted(unknown)}")

    # Exact type checks prevent YAML booleans from passing as integers.
    for key, expected in schema.items():
        value = data[key]
        field = f"{path}.{key}"
        if isinstance(expected, dict):
            _validate_schema(value, expected, field)
        else:
            types = expected if isinstance(expected, tuple) else (expected,)
            if type(value) not in types:
                names = ", ".join(item.__name__ for item in types)
                raise ConfigError(f"{field}: expected {names}, got {type(value).__name__}")
            if type(value) is float and not math.isfinite(value):
                raise ConfigError(f"{field}: must be finite")
            if isinstance(value, str) and not value.strip():
                raise ConfigError(f"{field}: must not be empty")


def _positive(section: dict, fields: tuple, path: str) -> None:
    """Check that specified non-null numeric fields are strictly positive.

    Args:
        section: Validated configuration section.
        fields: Names of fields that must be positive when populated.
        path: Dotted section name for error messages.
    """
    # Calibration fields can be null until independent measurements exist.
    for field in fields:
        value = section[field]
        if value is not None and value <= 0:
            raise ConfigError(f"{path}.{field}: must be positive")


def _validate_hardware(data: dict) -> None:
    """Check hardware parameters and consistency of conservative guards.

    Args:
        data: Structurally validated hardware configuration.
    """
    rc, motor, teensy = data["roboclaw"], data["motor"], data["teensy"]
    imu, thermistor, safety = data["imu"], data["thermistor"], data["safety"]

    # Validate serial addressing and the single supported motor channel.
    if not 128 <= rc["address"] <= 135 or rc["motor_channel"] != 1:
        raise ConfigError("hardware.roboclaw: invalid address or unsupported motor channel")
    if not Path(rc["port"]).is_absolute():
        raise ConfigError("hardware.roboclaw.port: expected absolute device path")
    _positive(rc, ("baud_rate", "expected_timeout_s"), "hardware.roboclaw")
    _positive(teensy, ("baud_rate", "serial_timeout_s"), "hardware.teensy")
    if not all(0 <= teensy[key] <= 65535 for key in ("usb_vid", "usb_pid")):
        raise ConfigError("hardware.teensy: USB IDs must fit 16 bits")

    # Preserve the raw controller readback shapes for later comparison.
    for key, length in (("expected_m1_current_limits_ca", 2),
                        ("expected_main_voltage_limits_dv", 3),
                        ("expected_encoder_modes", 2), ("expected_pin_functions", 5)):
        values = rc[key]
        if len(values) != length or any(type(v) is not int or v < 0 for v in values):
            raise ConfigError(f"hardware.roboclaw.{key}: expected {length} nonnegative integers")
    idle = rc["expected_pwm_idle"]
    if (len(idle) != 4 or any(type(idle[i]) not in NUMBER or not math.isfinite(idle[i])
                              or idle[i] < 0 for i in (0, 2))
            or any(type(idle[i]) is not bool for i in (1, 3))):
        raise ConfigError("hardware.roboclaw.expected_pwm_idle: expected number/bool pairs")
    if not 0 <= rc["expected_idle_status"] <= 0xFFFFFFFF:
        raise ConfigError("hardware.roboclaw.expected_idle_status: expected 32-bit status")

    # Reject invalid physical parameters before they enter unit conversions.
    _positive(motor, ("nominal_voltage_v", "nominal_current_a",
                      "nominal_torque_constant_nm_per_a", "nominal_counts_per_revolution"),
              "hardware.motor")
    _positive(imu, tuple(imu), "hardware.imu")
    _positive(thermistor, ("nominal_resistance_ohm", "fixed_resistance_ohm", "beta_k"),
              "hardware.thermistor")
    if thermistor["adc_resolution_bits"] != 12 or thermistor["nominal_temperature_c"] <= -273.15:
        raise ConfigError("hardware.thermistor: invalid ADC resolution or reference temperature")

    # Check distinct, ordered latch angles and nonoverlapping match windows.
    fixture = data["fixture"]
    angles = fixture["nominal_angles_deg"]
    tolerance = fixture["match_tolerance_deg"]
    if (len(angles) < 2 or any(type(a) not in NUMBER or not math.isfinite(a)
                               or not 0 <= a <= 180 for a in angles)
            or angles[0] != 0 or tolerance <= 0
            or any(b - a <= 2 * tolerance for a, b in zip(angles, angles[1:]))):
        raise ConfigError("hardware.fixture: invalid or overlapping latch angles")
    if not 0 < fixture["min_specific_force_g"] < 1 < fixture["max_specific_force_g"]:
        raise ConfigError("hardware.fixture: force window must contain 1 g")

    # The physical interface is read-only through Phase 5B; YAML cannot authorize motion.
    if safety["allow_motor_motion"]:
        raise ConfigError("hardware.safety.allow_motor_motion must remain false until physical actuation is qualified")
    _positive(safety, ("motor_current_limit_a", "regen_current_limit_a",
                       "min_bus_voltage_v", "max_bus_voltage_v", "idle_current_tolerance_a",
                       "max_telemetry_gap_s"), "hardware.safety")
    motor_limit, regen_limit = rc["expected_m1_current_limits_ca"]
    low, high, _ = rc["expected_main_voltage_limits_dv"]
    if not low / 10 <= safety["min_bus_voltage_v"] < safety["max_bus_voltage_v"] <= high / 10:
        raise ConfigError("hardware.safety: voltage window exceeds or conflicts with expected limits")
    if (safety["motor_current_limit_a"] > min(motor_limit / 100, motor["nominal_current_a"])
            or safety["regen_current_limit_a"] > regen_limit / 100
            or safety["idle_current_tolerance_a"] > min(safety["motor_current_limit_a"],
                                                         safety["regen_current_limit_a"])):
        raise ConfigError("hardware.safety: current limits conflict with expected limits")


def validate_config(name: str, data: dict) -> None:
    """Validate the structure and relevant constraints of a named configuration.

    Args:
        name: Configuration name without the .yaml extension.
        data: Parsed YAML mapping.

    Raises:
        ConfigError: If any required field or constraint is invalid.
    """
    # Apply the schema before reading nested values.
    if name not in SCHEMAS:
        raise ConfigError(f"Unknown configuration: {name}")
    _validate_schema(data, SCHEMAS[name], name)

    # Apply configuration-specific consistency checks.
    if name == "hardware":
        _validate_hardware(data)
    elif name == "testing":
        acquisition, tests = data["acquisition"], data["tests"]
        _positive(acquisition, tuple(acquisition), "testing.acquisition")
        _positive(tests, tuple(tests), "testing.tests")
        if acquisition["temperature_frequency_hz"] > acquisition["imu_frequency_hz"]:
            raise ConfigError("testing.acquisition: temperature rate exceeds combined sensor polling rate")
    elif name == "analysis":
        friction = data["friction"]
        _positive(friction, tuple(friction), "analysis.friction")
        if friction["min_samples"] < 4:
            raise ConfigError("analysis.friction: at least four observations required")
        stribeck = data["stribeck"]
        _positive(stribeck, tuple(stribeck), "analysis.stribeck")
        if (stribeck["min_samples"] < 7
                or stribeck["min_transition_rad_s"] >= stribeck["max_transition_rad_s"]
                or not 0.0001 <= stribeck["integration_step_s"] <= 0.02
                or not 1 <= stribeck["max_iterations"] <= 500
                or stribeck["min_relative_rmse_improvement"] >= 1):
            raise ConfigError("analysis.stribeck: invalid numerical bounds or coverage")
        trajectory = data["trajectory"]
        _positive(trajectory, tuple(trajectory), "analysis.trajectory")
        if (trajectory["min_samples"] < 3
                or trajectory["max_gap_s"] >= trajectory["window_s"]
                or not 0 < trajectory["min_coverage_fraction"] <= 1):
            raise ConfigError("analysis.trajectory: invalid window coverage or gap")
    elif name == "control":
        simulation = data["simulation"]
        _positive(simulation, tuple(simulation), "control.simulation")
        if not 0 < simulation["duty_raw"] <= simulation["max_pwm_raw"] <= 32767:
            raise ConfigError("control.simulation: invalid raw duty bounds")
        if (simulation["preflight_timeout_s"] <= simulation["stationary_dwell_s"]
                or simulation["release_timeout_s"] <= simulation["freewheel_dwell_s"]
                or simulation["coast_timeout_s"] <= simulation["stationary_dwell_s"]):
            raise ConfigError("control.simulation: timeout must exceed corresponding dwell")

        plateau = data["steady_state"]
        _positive(plateau, tuple(k for k in plateau if k != "pwm_tolerance_raw"),
                  "control.steady_state")
        if (plateau["min_samples"] < 3 or not 0 <= plateau["pwm_tolerance_raw"] <= 32767
                or plateau["max_gap_s"] >= plateau["window_s"]
                or plateau["rel_sd_percent"] >= 100
                or plateau["window_s"] + plateau["confirmation_s"] + plateau["measurement_s"]
                >= data["rpm_targeting"]["simulation_drive_duration_s"]):
            raise ConfigError("control.steady_state: invalid observation or measurement limits")

        # Check synthetic dispatch timings; these do not authorize motion.
        dispatch = data["command_dispatch"]
        _positive(dispatch, tuple(dispatch), "control.command_dispatch")
        if dispatch["acknowledgement_budget_s"] >= dispatch["refresh_interval_s"]:
            raise ConfigError("control.command_dispatch: acknowledgement budget must be shorter than refresh interval")

        # Validate the historical map and separate synthetic targeting envelope.
        rpm = data["rpm_targeting"]
        _positive(rpm, tuple(key for key in rpm if key != "calibration_points"),
                  "control.rpm_targeting")
        points = rpm["calibration_points"]
        if (len(points) < 2 or any(type(p) is not list or len(p) != 2
                or any(type(v) not in NUMBER or not math.isfinite(v) for v in p)
                or not 0 < p[0] <= 100 or p[1] <= 0 for p in points)
                or any(b[0] <= a[0] or b[1] <= a[1] for a, b in zip(points, points[1:]))):
            raise ConfigError("control.rpm_targeting: expected increasing duty/RPM pairs")
        if not simulation["duty_raw"] <= rpm["simulation_max_pwm_raw"] <= 32767:
            raise ConfigError("control.rpm_targeting: invalid synthetic PWM ceiling")
        if rpm["trim_interval_s"] < rpm["speed_window_s"]:
            raise ConfigError("control.rpm_targeting: trim interval shorter than observation window")
        if rpm["simulation_drive_duration_s"] <= rpm["trim_interval_s"]:
            raise ConfigError("control.rpm_targeting: drive duration must allow a trim evaluation")
        if (rpm["target_rel_percent"] >= 100 or rpm["max_trim_percent"] > 100
                or rpm["default_target_rpm"] + max(rpm["target_abs_rpm"],
                rpm["default_target_rpm"] * rpm["target_rel_percent"] / 100)
                >= rpm["simulation_max_rpm"]):
            raise ConfigError("control.rpm_targeting: invalid target tolerance or trim")
    elif name == "calibration":
        _positive(data["motor"], ("counts_per_revolution", "torque_constant_nm_per_a",
                                 "flywheel_inertia_kg_m2"), "calibration.motor")
        _positive(data["thermistor"], ("fixed_resistance_ohm",), "calibration.thermistor")
        if data["motor"]["current_gain"] == 0:
            raise ConfigError("calibration.motor.current_gain: must be nonzero when calibrated")

        # Validate three-axis calibration vectors without inventing default biases.
        for key, vector in data["imu"].items():
            if vector is None:
                continue
            if len(vector) != 3 or any(type(v) not in NUMBER or not math.isfinite(v) for v in vector):
                raise ConfigError(f"calibration.imu.{key}: expected three finite numbers")
            if key == "fixture_zero_specific_force_g" and not 0 < math.hypot(*vector) < math.inf:
                raise ConfigError("calibration.imu.fixture_zero_specific_force_g: expected nonzero finite vector")
            if key == "shaft_axis_imu" and not math.isclose(math.hypot(*vector), 1.0, abs_tol=1e-6):
                raise ConfigError("calibration.imu.shaft_axis_imu: expected a unit vector")


def load_config(name: str, config_dir: Path = CONFIG_DIR) -> dict:
    """Read a named YAML file and return its validated configuration.

    Args:
        name: Configuration name without the .yaml extension.
        config_dir: Directory containing YAML files; defaults to repository config/.

    Returns:
        Validated configuration dictionary, preserving null calibration values.

    Raises:
        ConfigError: If the file cannot be read, parsed, or validated.
    """
    # Restrict names to known configurations and resolve paths independently of cwd.
    if name not in SCHEMAS:
        raise ConfigError(f"Unknown configuration: {name}")
    path = Path(config_dir) / f"{name}.yaml"

    # Use a safe parser and report file context for all configuration errors.
    try:
        with path.open(encoding="utf-8") as stream:
            data = yaml.load(stream, Loader=UniqueKeyLoader)
        validate_config(name, data)
    except (OSError, UnicodeError, yaml.YAMLError, ConfigError) as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    return data
