"""Read-only combined acquisition with independent host and device timestamps."""

from dataclasses import asdict
import math
from time import monotonic_ns, sleep
from typing import Callable

from src.imu import Imu
from src.motor_telemetry import MotorTelemetry
from src.roboclaw_interface import RoboClawInterface
from src.teensy_interface import TeensyInterface
from src.thermistor import Thermistor


class CombinedAcquisition:
    """Collect one motor frame and one Teensy reply without issuing motor commands."""

    def __init__(self, hardware: dict, calibration: dict, motor: RoboClawInterface,
                 teensy: TeensyInterface):
        self.motor = motor
        self.teensy = teensy
        self.telemetry = MotorTelemetry(hardware, calibration)
        self.imu = Imu(hardware, calibration)
        self.thermistor = Thermistor(hardware, calibration)
        self.previous_motor = None
        self.previous_sensor = None
        self.device_elapsed_us = 0
        self.failed = False

    def capture(self, slot: int, scheduled_ns: int) -> dict:
        """Return raw and converted data, including partial evidence on failure.

        A failed capture latches the acquisition; restart with a new instance.
        Host transaction midpoints are timing proxies, not sensor sample times.
        """
        if self.failed:
            raise RuntimeError("Acquisition has failed; start a new session")
        record = {"slot": slot, "scheduled_ns": scheduled_ns, "host_start_ns": monotonic_ns(),
                  "motor_raw": None, "motor": None, "teensy_raw": None, "imu": None,
                  "thermistor": None, "timing": {}, "errors": {}, "accepted": False}
        try:
            frame = self.motor.read_frame()
            record["motor_raw"] = asdict(frame)
            self.motor.require_idle(frame)
            value = self.telemetry.convert(frame, self.previous_motor)
            record["motor"] = asdict(value)
            if value.encoder_delta_counts not in (None, 0):
                raise RuntimeError("Encoder changed during stationary capture")
        except Exception as exc:
            record["errors"]["motor"] = f"{type(exc).__name__}: {exc}"
        if not record["errors"]:
            try:
                sensor = self.teensy.read_sample()
                record["teensy_raw"] = asdict(sensor)
                if not (frame.host_start_ns <= frame.host_end_ns <= sensor.host_start_ns <= sensor.host_end_ns):
                    raise ValueError("Invalid sequential host transaction windows")
                enc_start, enc_end = frame.transaction_windows_ns["ReadEncM1"]
                if not frame.host_start_ns <= enc_start <= enc_end <= frame.host_end_ns:
                    raise ValueError("Encoder window outside motor transaction")
                timing = record["timing"]
                timing["encoder_host_midpoint_ns"] = (enc_start + enc_end) // 2
                timing["teensy_host_midpoint_ns"] = (sensor.host_start_ns + sensor.host_end_ns) // 2
                timing["host_midpoint_skew_ms"] = (timing["teensy_host_midpoint_ns"] - timing["encoder_host_midpoint_ns"]) / 1e6
                timing["device_delta_us"] = None
                timing["identical_adjacent_imu_raw"] = None
                if self.previous_sensor is not None:
                    old = self.previous_sensor
                    if sensor.sequence != (old.sequence + 1) % 2**32:
                        raise ValueError("Teensy sample sequence discontinuity")
                    delta = (sensor.device_time_us - old.device_time_us) % 2**32
                    if not 0 < delta < 2**31:
                        raise ValueError("Invalid Teensy timestamp progression")
                    self.device_elapsed_us += delta
                    timing["device_delta_us"] = delta
                    if old.imu_valid and sensor.imu_valid:
                        timing["identical_adjacent_imu_raw"] = (old.accel_raw == sensor.accel_raw and old.gyro_raw == sensor.gyro_raw)
                timing["device_elapsed_us"] = self.device_elapsed_us
            except Exception as exc:
                record["errors"]["teensy"] = f"{type(exc).__name__}: {exc}"
            else:
                # Conversion failures are independent: retain valid ADC data even if IMU fails.
                for key, converter in (("imu", self.imu), ("thermistor", self.thermistor)):
                    try:
                        record[key] = asdict(converter.convert(sensor))
                    except ValueError as exc:
                        record["errors"][key] = str(exc)
        record["host_end_ns"] = monotonic_ns()
        record["accepted"] = not record["errors"]
        self.failed = not record["accepted"]
        if record["accepted"]:
            self.previous_motor, self.previous_sensor = frame, sensor
        return record


def run_scheduled(capture: Callable, sink: Callable, rate_hz: float, duration_s: float,
                  clock: Callable = monotonic_ns, wait: Callable = sleep) -> dict:
    """Run scheduled captures without catch-up bursts or silent skipped slots.

    Args:
        capture: Callable accepting slot number and scheduled monotonic time.
        sink: Callable persisting each record before checking acceptance.
        rate_hz: Requested diagnostic rate, at most 100 Hz.
        duration_s: Requested duration, at most 120 s.
        clock: Injectable monotonic nanosecond clock.
        wait: Injectable sleep function accepting seconds.

    Returns:
        Counts of scheduled, acquired, missed and unattempted slots.
    """
    if not (math.isfinite(rate_hz) and 0 < rate_hz <= 100 and
            math.isfinite(duration_s) and 0 < duration_s <= 120):
        raise ValueError("Diagnostic rate must be in (0,100] Hz and duration in (0,120] s")
    period = round(1e9 / rate_hz)
    slots = math.ceil(duration_s * 1e9 / period)
    start = clock()
    slot = missed = acquired = 0
    failed = False
    while slot < slots:
        deadline = start + slot * period
        remaining = deadline - clock()
        if remaining > 0:
            wait(remaining / 1e9)
        skipped = min(slots - slot, max(0, (clock() - deadline) // period))
        slot += skipped
        missed += skipped
        if slot >= slots:
            break
        record = capture(slot, start + slot * period)
        sink(record)
        acquired += 1
        slot += 1
        if not record["accepted"]:
            failed = True
            break
    return {"scheduled_slots": slots, "acquired": acquired, "missed_slots": missed,
            "unattempted_slots": slots - slot, "failed": failed, "period_ns": period}
