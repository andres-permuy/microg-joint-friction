"""Interpret IMU frames without owning a serial connection."""

from dataclasses import dataclass
import math
import statistics

from src.config_loader import validate_config
from src.teensy_interface import SensorFrame, UINT32_MAX

STANDARD_GRAVITY = 9.80665


@dataclass(frozen=True)
class ImuMeasurement:
    """Converted specific force and angular velocity, with calibration state."""

    accel_g: tuple[float, float, float]
    gyro_deg_s: tuple[float, float, float]
    accel_m_s2: tuple[float, float, float]
    gyro_rad_s: tuple[float, float, float]
    accel_bias_applied: bool
    gyro_bias_applied: bool


class Imu:
    """Convert valid raw samples using nominal scales and optional measured biases."""

    def __init__(self, hardware: dict, calibration: dict):
        """Store validated scales and measured bias vectors.

        Args:
            hardware: Complete hardware configuration.
            calibration: Complete calibration configuration.
        """
        validate_config("hardware", hardware)
        validate_config("calibration", calibration)
        self.scales = dict(hardware["imu"])
        self.fixture = dict(hardware["fixture"])
        self.calibration = dict(calibration["imu"])

    def convert(self, frame: SensorFrame) -> ImuMeasurement:
        """Convert a valid frame while explicitly identifying applied bias corrections.

        Args:
            frame: Raw sample from the Teensy interface.

        Returns:
            Specific force and angular velocity in engineering and SI units.

        Raises:
            ValueError: If the IMU read was invalid.
        """
        if not frame.imu_valid:
            raise ValueError("Invalid IMU register read")
        # Apply nominal sensitivities; raw frames are retained separately.
        accel = tuple(v * self.scales["accelerometer_scale_g_per_count"] for v in frame.accel_raw)
        gyro = tuple(v * self.scales["gyroscope_scale_deg_s_per_count"] for v in frame.gyro_raw)
        accel_bias = self.calibration["accelerometer_bias_g"]
        gyro_bias = self.calibration["gyroscope_bias_deg_s"]
        # Unknown calibration is not reported as a measured zero bias.
        if accel_bias is not None:
            accel = tuple(v - b for v, b in zip(accel, accel_bias))
        if gyro_bias is not None:
            gyro = tuple(v - b for v, b in zip(gyro, gyro_bias))
        return ImuMeasurement(accel, gyro, tuple(v * STANDARD_GRAVITY for v in accel),
                              tuple(math.radians(v) for v in gyro),
                              accel_bias is not None, gyro_bias is not None)

    def shaft_angle_deg(self, measurement: ImuMeasurement) -> float:
        """Estimate signed-axis angle to gravity for a stationary fixture only.

        Args:
            measurement: Bias-corrected specific force from convert(). Caller
                must establish stationarity and acceptable acceleration magnitude.

        Returns:
            Angle in degrees, from 0 (along gravity) to 180 (opposite gravity).

        Raises:
            ValueError: If alignment or accelerometer bias is unknown, or force is zero.
        """
        axis = self.calibration["shaft_axis_imu"]
        norm = math.hypot(*measurement.accel_g)
        # At rest, specific force points opposite gravity; do not use it during motion.
        if axis is None or not measurement.accel_bias_applied or norm == 0:
            raise ValueError("Shaft alignment and accelerometer bias must be calibrated")
        cosine = -sum(a * s for a, s in zip(measurement.accel_g, axis)) / norm
        return math.degrees(math.acos(max(-1.0, min(1.0, cosine))))


    def estimate_fixture_orientation(self, accel_g: tuple[float, float, float]) -> dict:
        """Estimate stationary tilt relative to the vertical fixture reference.

        Args:
            accel_g: Mean specific force in g, converted with this instance's
                calibration. Caller must establish stationary bench conditions.

        Returns:
            Continuous angle, matching nominal latch or None, and error to the
            nearest latch. This is a relative estimate, not absolute alignment.

        Raises:
            ValueError: If the reference or force magnitude is unsuitable.
        """
        reference = self.calibration["fixture_zero_specific_force_g"]
        if reference is None:
            raise ValueError("Vertical fixture reference is not calibrated")
        # Apply the same optional bias correction to the stored raw reference.
        bias = self.calibration["accelerometer_bias_g"]
        if bias is not None:
            reference = tuple(a - b for a, b in zip(reference, bias))
        if len(accel_g) != 3 or not all(math.isfinite(a) for a in accel_g):
            raise ValueError("Expected three finite acceleration components")
        ref_norm = math.hypot(*reference)
        norm = math.hypot(*accel_g)
        low = self.fixture["min_specific_force_g"]
        high = self.fixture["max_specific_force_g"]
        # Near-1 g is necessary but not sufficient to establish stationarity.
        if not (low <= norm <= high and low <= ref_norm <= high):
            raise ValueError("Specific force outside stationary fixture range")
        # Relative angle is independent of an assumed PCB mounting orientation.
        cosine = sum(a * b for a, b in zip(accel_g, reference)) / (norm * ref_norm)
        angle = math.degrees(math.acos(max(-1.0, min(1.0, cosine))))
        nearest = min(self.fixture["nominal_angles_deg"], key=lambda a: abs(a - angle))
        error = angle - nearest
        # Do not clamp continuous estimates or silently snap intermediate angles.
        return {"estimated_fixture_angle_deg": angle,
                "matched_nominal_angle_deg": nearest if abs(error) <= self.fixture["match_tolerance_deg"] else None,
                "nearest_nominal_angle_deg": nearest, "error_to_nearest_deg": error}


def summarize_imu(frames: list[SensorFrame], imu: Imu) -> dict:
    """Summarize raw valid samples, polling cadence and repeated register values.

    Args:
        frames: Consecutive acquired frames, including invalid reads if present.
        imu: Converter configured with nominal or measured biases.

    Returns:
        JSON-compatible statistics; identical values are not proof of stale data.
    """
    valid = [frame for frame in frames if frame.imu_valid]
    converted = [imu.convert(frame) for frame in valid]
    summary = {"frames": len(frames), "valid_frames": len(valid),
               "invalid_frames": len(frames) - len(valid)}
    # Estimate cadence from host request starts, not from device clock assumptions.
    if len(frames) > 1:
        elapsed = (frames[-1].host_start_ns - frames[0].host_start_ns) / 1e9
        summary["host_poll_hz"] = (len(frames) - 1) / elapsed if elapsed > 0 else None
        intervals = [(b.host_start_ns - a.host_start_ns) / 1e6 for a, b in zip(frames, frames[1:])]
        summary["host_interval_ms"] = {"mean": statistics.mean(intervals), "max": max(intervals)}
    # Count repeated raw six-axis records only across adjacent valid frames.
    pairs = [(a, b) for a, b in zip(frames, frames[1:]) if a.imu_valid and b.imu_valid]
    repeats = sum(a.accel_raw == b.accel_raw and a.gyro_raw == b.gyro_raw for a, b in pairs)
    summary["identical_adjacent_raw_fraction"] = repeats / len(pairs) if pairs else None
    summary["sequence_discontinuities"] = sum(b.sequence != ((a.sequence + 1) & UINT32_MAX)
                                              for a, b in zip(frames, frames[1:]))
    summary["device_timestamp_decreases"] = sum(b.device_time_us < a.device_time_us
                                                 for a, b in zip(frames, frames[1:]))
    # Retain uncorrected gyro means for bias estimation even when calibration exists.
    if converted:
        for field in ("accel_g", "gyro_deg_s"):
            columns = list(zip(*(getattr(sample, field) for sample in converted)))
            summary[field] = {"mean": [statistics.mean(col) for col in columns],
                              "sample_std": [statistics.stdev(col) if len(col) > 1 else None
                                             for col in columns]}
        summary["accel_norm_g_mean"] = statistics.mean(math.hypot(*m.accel_g) for m in converted)
        summary["raw_gyro_mean_deg_s"] = [statistics.mean(col) * imu.scales["gyroscope_scale_deg_s_per_count"]
                                          for col in zip(*(frame.gyro_raw for frame in valid))]
        # Estimate orientation from the mean vector, not the mean of noisy angles.
        if imu.calibration["fixture_zero_specific_force_g"] is not None:
            try:
                summary["fixture_orientation"] = imu.estimate_fixture_orientation(
                    tuple(summary["accel_g"]["mean"]))
            except ValueError as exc:
                summary["fixture_orientation"] = {"error": str(exc)}
    return summary
