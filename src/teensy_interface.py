"""USB request/response interface for the existing 14-field Teensy protocol."""

from dataclasses import dataclass
from time import monotonic_ns, sleep

from src.config_loader import validate_config

# Protocol framing constants, not experimental configuration parameters.
MAX_LINE_BYTES = 256
UINT32_MAX = 2**32 - 1


@dataclass(frozen=True)
class SensorFrame:
    """Raw sensor values, device timestamp, and host transaction window."""

    sequence: int
    device_time_us: int
    imu_valid: bool
    gyro_raw: tuple[int, int, int]
    accel_raw: tuple[int, int, int]
    thermistor_adc: tuple[int, int, int, int, int]
    host_start_ns: int
    host_end_ns: int


class TeensyInterface:
    """Own one USB serial connection shared by the IMU and thermistor."""

    def __init__(self, hardware: dict):
        """Store validated hardware settings without opening a serial port.

        Args:
            hardware: Complete validated hardware configuration.
        """
        validate_config("hardware", hardware)
        self.config = dict(hardware["teensy"])
        self.adc_max = (1 << hardware["thermistor"]["adc_resolution_bits"]) - 1
        self.port = None
        self._serial = None

    def __enter__(self):
        """Discover exactly one Teensy and open its native USB serial port.

        Returns:
            The connected Teensy interface.

        Raises:
            RuntimeError: If device discovery is ambiguous or unsuccessful.
        """
        import serial
        from serial.tools import list_ports

        if self._serial is not None:
            raise RuntimeError("Teensy is already open")
        # Match USB identity, not the dynamically assigned ttyACM number.
        matches = [p.device for p in list_ports.comports()
                   if (p.vid, p.pid) == (self.config["usb_vid"], self.config["usb_pid"])]
        if len(matches) != 1:
            raise RuntimeError(f"Expected exactly one Teensy, found {matches!r}")
        self.port = matches[0]
        timeout = self.config["serial_timeout_s"]
        self._serial = serial.Serial(self.port, self.config["baud_rate"],
                                     timeout=timeout, write_timeout=timeout,
                                     exclusive=True)
        try:
            # Retain the startup settling delay used in the validated diagnostic.
            sleep(1.0)
            self._serial.reset_input_buffer()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        """Release the serial port when leaving the context."""
        self.close()

    def close(self) -> None:
        """Close an open serial connection; repeated calls are harmless."""
        if self._serial is not None:
            connection, self._serial = self._serial, None
            connection.close()

    def _request(self, command: str) -> tuple[str, int, int]:
        """Exchange a single newline-delimited request and response.

        Args:
            command: Command selected by this interface's public methods.

        Returns:
            Response text and host monotonic start/end timestamps in ns.

        Raises:
            RuntimeError: On partial, oversized, non-ASCII, or failed responses.
        """
        if self._serial is None:
            raise RuntimeError("Teensy connection is not open")
        # A partial response can desynchronize the stream; close on failure.
        try:
            payload = (command + "\n").encode("ascii")
            start = monotonic_ns()
            if self._serial.write(payload) != len(payload):
                raise RuntimeError("Incomplete serial write")
            raw = self._serial.read_until(b"\n", size=MAX_LINE_BYTES)
            end = monotonic_ns()
            if not raw.endswith(b"\n") or len(raw) >= MAX_LINE_BYTES:
                raise RuntimeError(f"Incomplete or oversized reply: {raw!r}")
            return raw.decode("ascii").strip(), start, end
        except Exception as exc:
            self.close()
            raise RuntimeError(f"Teensy {command} failed: {exc}") from exc

    def check_protocol(self) -> dict[str, str]:
        """Verify PING, STATUS and the sensor firmware's IMU_STATUS handler.

        Returns:
            Mapping of successful commands to their response strings.

        Raises:
            RuntimeError: If firmware is incompatible or IMU initialization failed.
        """
        replies = {}
        # PING alone is insufficient to distinguish starter and sensor firmware.
        for command, expected in (("PING", "PONG"), ("STATUS", "TEENSY_OK"),
                                  ("IMU_STATUS", "IMU_OK")):
            response, _, _ = self._request(command)
            if response != expected:
                self.close()
                raise RuntimeError(f"{command}: expected {expected!r}, got {response!r}")
            replies[command] = response
        return replies

    def read_sample(self) -> SensorFrame:
        """Request one sample and decode the existing 14-field CSV protocol.

        Returns:
            Raw sensor frame, retaining the IMU validity flag and ADC placeholders.

        Raises:
            RuntimeError: If the response violates the current protocol.
        """
        response, start, end = self._request("SAMPLE")
        try:
            # Field order is fixed by the restored Teensy firmware source.
            fields = response.split(",")
            if len(fields) != 14:
                raise ValueError(f"Expected 14 fields, got {len(fields)}: {response!r}")
            values = tuple(int(field) for field in fields)
            sequence, timestamp, valid = values[:3]
            gyro, accel, adc = values[3:6], values[6:9], values[9:14]
            # Preserve uint32 wrap behavior and validate signed IMU raw counts.
            if not (0 <= sequence <= UINT32_MAX and 0 <= timestamp <= UINT32_MAX):
                raise ValueError("Sequence or device timestamp outside uint32 range")
            if valid not in (0, 1) or any(not -32768 <= x <= 32767 for x in (*gyro, *accel)):
                raise ValueError("Invalid IMU flag or signed 16-bit sensor count")
            if not 0 <= adc[0] <= self.adc_max or adc[1:] != (-1, -1, -1, -1):
                raise ValueError(f"Invalid ADC value or unexpected channel layout: {adc!r}")
        except ValueError as exc:
            # Refuse incompatible firmware rather than continuing with corrupt data.
            self.close()
            raise RuntimeError(f"Invalid SAMPLE: {exc}") from exc
        return SensorFrame(sequence, timestamp, bool(valid), gyro, accel, adc,
                           start, end)
