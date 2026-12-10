"""Offline plateau detection, independent of the motor command lifecycle."""

from collections import deque
from dataclasses import dataclass
from enum import Enum
import math
from statistics import fmean, stdev

from src.config_loader import validate_config


class PlateauState(str, Enum):
    """Distinguish settling, confirmation and continuous measurement."""

    SETTLE = "settle"
    CONFIRM = "confirm"
    MEASURE = "measure"
    COMPLETE = "complete"


@dataclass(frozen=True)
class PlateauObservation:
    """One drive observation on a common monotonic clock.

    The caller supplies a valid flag after telemetry checks and a fresh PWM
    value only on rows with a new electrical transaction. Command changes
    must be reflected in command_raw before the corresponding observation.
    """

    time_s: float
    rpm: float
    command_raw: int
    applied_pwm_raw: int | None
    valid: bool = True


@dataclass(frozen=True)
class PlateauResult:
    """Evidence for the current window, not a safety or torque certificate."""

    state: PlateauState
    reason: str
    mean_rpm: float | None = None
    sd_rpm: float | None = None
    slope_rpm_s: float | None = None
    window_span_s: float = 0.0
    window_samples: int = 0
    measurement_start_s: float | None = None
    measurement_end_s: float | None = None


class SteadyStateDetector:
    """Require stable speed, constant duty and uninterrupted observation dwell."""

    def __init__(self, control: dict, target_rpm: float | None = None):
        """Use an explicit target, or detect stability alone for fixed-duty replay."""
        validate_config("control", control)
        self.settings = dict(control["steady_state"])
        if target_rpm is not None and (type(target_rpm) not in (int, float)
                or not math.isfinite(target_rpm) or target_rpm < self.settings["min_rpm"]):
            raise ValueError("Invalid plateau target")
        self.target = target_rpm
        target_settings = control["rpm_targeting"]
        self.band = None if target_rpm is None else max(target_settings["target_abs_rpm"],
                    target_rpm * target_settings["target_rel_percent"] / 100)
        self._last_time = None
        self.reset()

    def reset(self) -> None:
        """Discard evidence on a command change, release, gap or invalid reading."""
        self._points = deque()
        self._command = None
        self._last_pwm = None
        self._stable_since = None
        self._measure_since = None

    def update(self, observation: PlateauObservation) -> PlateauResult:
        """Evaluate one drive row; a complete window is not latched forever."""
        t, rpm, command, pwm = (observation.time_s, observation.rpm,
                               observation.command_raw, observation.applied_pwm_raw)
        cfg = self.settings
        if (type(t) not in (int, float) or not math.isfinite(t) or t < 0
                or (self._last_time is not None and t <= self._last_time)):
            self.reset()
            raise ValueError("Nonmonotonic or invalid plateau time")
        gap = self._last_time is not None and t - self._last_time > cfg["max_gap_s"]
        self._last_time = t
        if (type(observation.valid) is not bool or type(rpm) not in (int, float)
                or not math.isfinite(rpm) or type(command) is not int or not 0 <= command <= 32767
                or (pwm is not None and (type(pwm) is not int or not -32768 <= pwm <= 32767))):
            self.reset()
            raise ValueError("Malformed plateau observation")
        if not observation.valid or command == 0 or rpm <= 0:
            self.reset()
            return PlateauResult(PlateauState.SETTLE, "Invalid drive evidence or nonpositive speed")
        if gap or command != self._command:
            self.reset()
            self._command = command
        if pwm is not None:
            if abs(pwm - command) > cfg["pwm_tolerance_raw"]:
                self.reset()
                return PlateauResult(PlateauState.SETTLE, "Applied PWM differs from command")
            # A late fresh transaction cannot bridge a missing electrical interval.
            if self._last_pwm is not None and t - self._last_pwm > cfg["max_gap_s"]:
                self.reset()
                self._command = command
            self._last_pwm = t
        if self._last_pwm is None or t - self._last_pwm > cfg["max_gap_s"]:
            self.reset()
            return PlateauResult(PlateauState.SETTLE, "Missing recent PWM evidence")
        self._points.append((t, rpm))
        cutoff = t - cfg["window_s"]
        while len(self._points) > 1 and self._points[1][0] <= cutoff + 1e-12:
            self._points.popleft()
        span = t - self._points[0][0]
        n = len(self._points)
        if span + 1e-12 < cfg["window_s"] or n < cfg["min_samples"]:
            self._stable_since = self._measure_since = None
            return PlateauResult(PlateauState.SETTLE, "Awaiting full speed window",
                                 window_span_s=span, window_samples=n)
        times = [x - t for x, _ in self._points]
        speeds = [v for _, v in self._points]
        mt, mv = fmean(times), fmean(speeds)
        sd = stdev(speeds)
        slope = sum((x-mt)*(v-mv) for x, v in zip(times, speeds)) / sum((x-mt)**2 for x in times)
        metrics = dict(mean_rpm=mv, sd_rpm=sd, slope_rpm_s=slope,
                       window_span_s=span, window_samples=n)
        stable = (min(speeds) >= cfg["min_rpm"]
                  and sd <= max(cfg["abs_sd_rpm"], mv*cfg["rel_sd_percent"]/100)
                  and abs(slope) <= cfg["max_slope_rpm_s"]
                  and (self.target is None or all(abs(v-self.target) <= self.band for v in speeds)))
        if not stable:
            self._stable_since = self._measure_since = None
            return PlateauResult(PlateauState.SETTLE, "Speed window outside stability or target criteria", **metrics)
        if self._stable_since is None:
            self._stable_since = t
        if t - self._stable_since + 1e-12 < cfg["confirmation_s"]:
            return PlateauResult(PlateauState.CONFIRM, "Confirming continuous stability", **metrics)
        if self._measure_since is None:
            self._measure_since = t
        if t - self._measure_since + 1e-12 < cfg["measurement_s"]:
            return PlateauResult(PlateauState.MEASURE, "Acquiring continuous plateau", **metrics,
                                 measurement_start_s=self._measure_since)
        return PlateauResult(PlateauState.COMPLETE, "Speed plateau criteria satisfied", **metrics,
                             measurement_start_s=self._measure_since, measurement_end_s=t)


class EncoderPlateauSpeed:
    """Trailing count-displacement average for scientific plateau detection.

    Not a safety estimator. All original overspeed checks remain independent.
    Require a full 250 ms window and never bridge a missing telemetry interval.
    """
    WINDOW_S = 0.25
    MAX_GAP_S = 0.05
    POLICY = "encoder-displacement-250ms-v1"

    def __init__(self, counts_per_revolution):
        if type(counts_per_revolution) not in (int, float) or not math.isfinite(counts_per_revolution) or counts_per_revolution <= 0:
            raise ValueError("Invalid encoder CPR")
        self.cpr = counts_per_revolution
        self.reset()

    def reset(self):
        self._history = deque()

    def update(self, t, count):
        if not math.isfinite(t) or not math.isfinite(count):
            self.reset()
            raise ValueError("Invalid plateau encoder observation")
        if self._history and not 0 < t - self._history[-1][0] <= self.MAX_GAP_S:
            self.reset()
        self._history.append((t, count))
        while len(self._history) > 1 and t - self._history[1][0] >= self.WINDOW_S:
            self._history.popleft()
        t0, c0 = self._history[0]
        span = t - t0
        if span < self.WINDOW_S:
            return None
        return 60 * (count - c0) / (self.cpr * span)


class WideEncoderPlateauSpeed(EncoderPlateauSpeed):
    """One-second encoder displacement for wide-speed scientific plateaus.

    Same gap policy and independent hard overspeed guards as the short-window
    estimator. The longer averaging interval reduces asynchronous count-update
    noise; it does not redefine instantaneous speed or physical safety limits.
    """
    WINDOW_S = 1.0
    POLICY = "encoder-displacement-1000ms-v1"
