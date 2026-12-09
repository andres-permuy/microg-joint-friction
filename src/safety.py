"""Offline motor telemetry checks. Not an independent physical safety interlock."""

from src.config_loader import validate_config
from src.motor_telemetry import MotorMeasurement, MotorTelemetry
from src.roboclaw_interface import MotorFrame

# Controller status bits, RoboClaw manual command 90.
M1_IDLE = 0x01000000
M2_IDLE = 0x02000000


class SafetyViolation(RuntimeError):
    """Indicate that the simulated trial must stop and latch a fault."""


class MotorSafety:
    """Validate synthetic frames against the existing telemetry limits."""

    def __init__(self, hardware: dict, calibration: dict, control: dict):
        """Initialize the telemetry checks without connecting to any hardware.

        Args:
            hardware: Validated apparatus configuration.
            calibration: Calibration configuration, with unknown values allowed.
            control: Simulation-only control settings.
        """
        for name, data in (("hardware", hardware), ("calibration", calibration),
                           ("control", control)):
            validate_config(name, data)
        self.limits = dict(hardware["safety"])
        self.simulation = dict(control["simulation"])
        self.telemetry = MotorTelemetry(hardware, calibration)

    def check(self, frame: MotorFrame, previous: MotorFrame | None,
              now_ns: int) -> MotorMeasurement:
        """Reject stale, malformed or out-of-envelope synthetic telemetry.

        Args:
            frame: Current raw frame.
            previous: Last accepted frame from the same trial, if present.
            now_ns: Current monotonic time on the same clock as the frames.

        Returns:
            Converted motor measurement for state transitions.

        Raises:
            SafetyViolation: If a telemetry check fails.
        """
        # Verify freshness using host acquisition bounds, not the controller clock.
        gap_ns = self.limits["max_telemetry_gap_s"] * 1e9
        if not (type(now_ns) is int and type(frame.host_start_ns) is int
                and type(frame.host_end_ns) is int
                and 0 <= frame.host_start_ns <= frame.host_end_ns <= now_ns
                and now_ns - frame.host_start_ns <= gap_ns):
            raise SafetyViolation("Stale or invalid frame time")
        if previous is not None and not (
                previous.host_end_ns <= frame.host_start_ns
                and 0 < frame.host_end_ns - previous.host_end_ns <= gap_ns):
            raise SafetyViolation("Telemetry gap, repeated frame or overlapping frame")

        # Only M1/M2 idle bits may be present; M2 is always unused and idle.
        if (type(frame.status_raw) is not int
                or frame.status_raw not in (M2_IDLE, M1_IDLE | M2_IDLE)):
            raise SafetyViolation(f"Unexpected controller status: {frame.status_raw!r}")
        if (len(frame.pwm_raw) != 2 or len(frame.current_ca) != 2
                or any(type(v) is not int for v in (*frame.pwm_raw, *frame.current_ca,
                    frame.bus_voltage_dv, frame.encoder_count_raw, frame.encoder_status_raw,
                    frame.speed_raw, frame.speed_status_raw))):
            raise SafetyViolation("Malformed motor telemetry")
        if frame.pwm_raw[1] != 0 or not 0 <= frame.pwm_raw[0] <= self.simulation["max_pwm_raw"]:
            raise SafetyViolation("Unexpected PWM output")

        # Preserve existing signed reported-current guards; these are not torque calibration.
        current_a = frame.current_ca[0] / 100
        if not -self.limits["regen_current_limit_a"] <= current_a <= self.limits["motor_current_limit_a"]:
            raise SafetyViolation("M1 reported current outside limits")
        if abs(frame.current_ca[1] / 100) > self.limits["idle_current_tolerance_a"]:
            raise SafetyViolation("Unexpected M2 current")
        if not self.limits["min_bus_voltage_v"] <= frame.bus_voltage_dv / 10 <= self.limits["max_bus_voltage_v"]:
            raise SafetyViolation("Bus voltage outside limits")

        # Preserve only a forward-motion simulation until physical direction is verified.
        if not 0 <= frame.speed_raw <= 0xFFFFFFFF or frame.speed_status_raw not in (0, 1):
            raise SafetyViolation("Invalid speed register")
        if frame.speed_raw and frame.speed_status_raw != 0:
            raise SafetyViolation("Unexpected reverse or ambiguous speed")
        rpm = frame.speed_raw * 60 / self.telemetry.cpr
        if rpm > self.simulation["max_rpm"]:
            raise SafetyViolation("Reported speed exceeds simulated envelope")

        # Validate encoder transaction timing and use independent count displacement.
        try:
            start, end = frame.transaction_windows_ns["ReadEncM1"]
            if not (type(start) is int and type(end) is int
                    and frame.host_start_ns <= start <= end <= frame.host_end_ns):
                raise ValueError("Encoder transaction outside frame")
            measured = self.telemetry.convert(frame, previous)
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise SafetyViolation(f"Invalid encoder measurement: {exc}") from exc
        if measured.encoder_delta_rpm is not None and not (
                0 <= measured.encoder_delta_rpm <= self.simulation["max_rpm"]):
            raise SafetyViolation("Encoder velocity outside simulated forward envelope")
        return measured

    def idle_output(self, frame: MotorFrame) -> bool:
        """Check operational zero-drive indicators, not physical freewheel proof.

        Args:
            frame: A frame already accepted by check().

        Returns:
            True if idle status, zero PWM and reported idle current agree.
        """
        # Reported zero current alone is not evidence of zero winding current.
        return (frame.status_raw == M1_IDLE | M2_IDLE
                and frame.pwm_raw == (0, 0)
                and all(abs(value / 100) <= self.limits["idle_current_tolerance_a"]
                        for value in frame.current_ca))
