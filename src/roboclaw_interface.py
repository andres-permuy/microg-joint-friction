"""Read-only USB packet-serial access to the experiment's RoboClaw M1."""

from dataclasses import dataclass
from time import monotonic_ns

from src.config_loader import validate_config


@dataclass(frozen=True)
class MotorFrame:
    """Raw SDK measurements and host monotonic transaction windows (ns)."""

    encoder_count_raw: int
    encoder_status_raw: int
    speed_raw: int
    speed_status_raw: int
    pwm_raw: tuple[int, int]
    current_ca: tuple[int, int]
    bus_voltage_dv: int
    status_raw: int
    host_start_ns: int
    host_end_ns: int
    transaction_windows_ns: dict[str, tuple[int, int]]


class RoboClawInterface:
    """Own a single RoboClaw connection; no actuation or settings writes."""

    def __init__(self, hardware: dict):
        """Store validated hardware settings without opening a device.

        Args:
            hardware: Complete validated hardware configuration.
        """
        # Validate even when a caller supplies a custom configuration.
        validate_config("hardware", hardware)
        self.config = dict(hardware["roboclaw"])
        self.safety = dict(hardware["safety"])
        self._client = None

    def __enter__(self):
        """Open the USB connection.

        Returns:
            The connected RoboClaw interface.

        Raises:
            RuntimeError: If the connection cannot be opened.
        """
        from basicmicro import Basicmicro

        if self._client is not None:
            raise RuntimeError("RoboClaw is already open")
        # Use the stable controller-specific device path from YAML.
        self._client = Basicmicro(self.config["port"], self.config["baud_rate"])
        try:
            if not self._client.Open():
                raise RuntimeError("Could not open RoboClaw USB connection")
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        """Release the USB resource when leaving the context."""
        self.close()

    def close(self) -> None:
        """Close an open connection; repeated calls are harmless."""
        if self._client is not None:
            client, self._client = self._client, None
            client.close()

    def _read(self, command: str, count: int, windows: dict | None = None) -> tuple:
        """Validate a read response and optionally record its host time window.

        Args:
            command: SDK read method name selected by this interface.
            count: Expected number of payload fields after the success flag.
            windows: Optional dictionary for transaction start/end timestamps.

        Returns:
            Payload tuple, without the SDK success flag.

        Raises:
            RuntimeError: On a closed connection or invalid SDK response.
        """
        if self._client is None:
            raise RuntimeError("RoboClaw connection is not open")
        # Record the host time surrounding the SDK call, not sensor sample time.
        start = monotonic_ns()
        try:
            reply = getattr(self._client, command)(self.config["address"])
        except Exception as exc:
            raise RuntimeError(f"{command} raised: {exc}") from exc
        finally:
            if windows is not None:
                windows[command] = (start, monotonic_ns())
        # SDK 2.0.10 returns either True or integer 1 for successful reads.
        if (not isinstance(reply, (tuple, list)) or len(reply) != count + 1
                or type(reply[0]) not in (bool, int) or reply[0] != 1):
            raise RuntimeError(f"{command} invalid/failed reply: {reply!r}")
        return tuple(reply[1:])

    def read_configuration(self) -> dict:
        """Read the controller settings covered by the Phase 0 baseline.

        Returns:
            Mapping of configuration names to actual readback values.
        """
        # These reply shapes match the verified firmware/SDK pair.
        fields = (
            ("expected_firmware", "ReadVersion", 1),
            ("expected_m1_current_limits_ca", "ReadM1MaxCurrent", 2),
            ("expected_main_voltage_limits_dv", "ReadMinMaxMainVoltages", 3),
            ("expected_pwm_idle", "GetPWMIdle", 4),
            ("expected_timeout_s", "GetTimeout", 1),
            ("expected_encoder_modes", "ReadEncoderModes", 2),
            ("expected_pin_functions", "ReadPinFunctions", 5),
        )
        actual = {}
        for key, command, count in fields:
            values = self._read(command, count)
            if key == "expected_firmware":
                if not isinstance(values[0], str):
                    raise RuntimeError(f"Unexpected firmware reply: {values!r}")
                actual[key] = values[0].strip()
            else:
                actual[key] = values[0] if count == 1 else list(values)
        return actual

    def require_configuration(self, actual: dict) -> None:
        """Reject deviations from the verified controller configuration.

        Args:
            actual: Result of read_configuration().

        Raises:
            RuntimeError: If any required readback is missing or differs.
        """
        # Compare against every persistent baseline field, not status telemetry.
        keys = [key for key in self.config if key.startswith("expected_")
                and key != "expected_idle_status"]
        differences = [f"{key}: actual={actual.get(key)!r}, "
                       f"expected={self.config[key]!r}"
                       for key in keys if actual.get(key) != self.config[key]]
        if differences:
            raise RuntimeError("Configuration mismatch: " + "; ".join(differences))

    def read_frame(self) -> MotorFrame:
        """Read six telemetry registers in a fixed sequential order.

        Returns:
            Raw telemetry, with independent host timestamps for each call.

        Raises:
            RuntimeError: If any read fails or returns unexpected data types.
        """
        start = monotonic_ns()
        windows = {}
        # Preserve direction/status bytes instead of assuming signed speed.
        encoder = self._read("ReadEncM1", 2, windows)
        speed = self._read("ReadSpeedM1", 2, windows)
        pwm = self._read("ReadPWMs", 2, windows)
        current = self._read("ReadCurrents", 2, windows)
        voltage, = self._read("ReadMainBatteryVoltage", 1, windows)
        status, = self._read("ReadError", 1, windows)
        end = monotonic_ns()
        if any(type(value) is not int for value in
               (*encoder, *speed, *pwm, *current, voltage, status)):
            raise RuntimeError("Unexpected non-integer motor telemetry")
        # Keep SDK values unmodified; physical calibration belongs to Phase 4.
        return MotorFrame(*encoder, *speed, pwm, current, voltage, status,
                          start, end, windows)

    def require_idle(self, frame: MotorFrame) -> None:
        """Check a diagnostic frame against the idle-only acceptance limits.

        Args:
            frame: Raw telemetry returned by read_frame().

        Raises:
            RuntimeError: On unexpected status, motion, current, or bus voltage.
        """
        # Reject all unexpected flags, including transient startup warnings.
        if frame.status_raw != self.config["expected_idle_status"]:
            raise RuntimeError(f"Unexpected status 0x{frame.status_raw:08X}")
        if any(frame.pwm_raw) or frame.speed_raw != 0:
            raise RuntimeError("Controller is not stationary at zero PWM")
        if any(abs(value / 100) > self.safety["idle_current_tolerance_a"]
               for value in frame.current_ca):
            raise RuntimeError(f"Unexpected idle current: {frame.current_ca} cA")
        # Apply the same conservative voltage window as the verified preflight.
        if not (self.safety["min_bus_voltage_v"] <= frame.bus_voltage_dv / 10
                <= self.safety["max_bus_voltage_v"]):
            raise RuntimeError(f"Bus voltage outside limits: {frame.bus_voltage_dv} dV")
