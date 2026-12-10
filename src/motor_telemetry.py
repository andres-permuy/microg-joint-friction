"""Interpret raw motor telemetry without assuming an unverified speed direction."""

from dataclasses import dataclass

from src.roboclaw_interface import MotorFrame


@dataclass(frozen=True)
class MotorMeasurement:
    """Reported electrical values and encoder-derived, interval-average motion."""

    current_a: tuple[float, float]
    bus_voltage_v: float
    encoder_delta_counts: int | None
    encoder_interval_s: float | None
    encoder_delta_rpm: float | None
    counts_per_revolution: int
    cpr_calibrated: bool


class MotorTelemetry:
    """Convert frames without owning a serial port or commanding motion."""

    def __init__(self, hardware: dict, calibration: dict):
        """Select the encoder scale and maximum allowed frame gap.

        Args:
            hardware: Validated hardware configuration.
            calibration: Validated calibration configuration.
        """
        # Do not silently label the nominal encoder resolution as calibrated.
        measured_cpr = calibration["motor"]["counts_per_revolution"]
        self.cpr_calibrated = measured_cpr is not None
        self.cpr = (measured_cpr if self.cpr_calibrated else
                    hardware["motor"]["nominal_counts_per_revolution"])
        self.max_gap_s = hardware["safety"]["max_telemetry_gap_s"]

    def convert(self, frame: MotorFrame, previous: MotorFrame | None = None) -> MotorMeasurement:
        """Convert reported electrical units and optional encoder displacement.

        Args:
            frame: Current raw motor telemetry frame.
            previous: Previous frame from the same uninterrupted acquisition.

        Returns:
            Converted values, with interval fields unset for the first frame.

        Raises:
            ValueError: If encoder values, timestamps or interval are invalid.
        """
        # Current remains the signed controller report, not calibrated armature current.
        current = tuple(value / 100 for value in frame.current_ca)
        voltage = frame.bus_voltage_dv / 10
        delta = interval = rpm = None
        modulus = 2**32  # Quadrature encoder register width, not a tuning setting.
        if not -(modulus // 2) <= frame.encoder_count_raw < modulus:
            raise ValueError("Encoder value outside 32-bit register representation")
        if previous is not None:
            if not -(modulus // 2) <= previous.encoder_count_raw < modulus:
                raise ValueError("Previous encoder value outside 32-bit register representation")
            # Use the individual encoder transaction midpoints, not frame end times.
            start, end = frame.transaction_windows_ns["ReadEncM1"]
            old_start, old_end = previous.transaction_windows_ns["ReadEncM1"]
            if end < start or old_end < old_start or start < old_end:
                raise ValueError("Invalid or overlapping encoder transaction windows")
            interval = ((start - old_start) + (end - old_end)) / 2e9
            if not 0 < interval <= self.max_gap_s:
                raise ValueError(f"Encoder interval outside valid gap: {interval:.6f} s")
            # Map differences into the signed 32-bit range across register rollover.
            delta = (frame.encoder_count_raw - previous.encoder_count_raw + modulus // 2) % modulus - modulus // 2
            if delta == -modulus // 2:
                raise ValueError("Ambiguous half-register encoder displacement")
            # This is interval-average encoder velocity, not instantaneous controller speed.
            rpm = delta * 60 / (self.cpr * interval)
        return MotorMeasurement(current, voltage, delta, interval, rpm, self.cpr, self.cpr_calibrated)
