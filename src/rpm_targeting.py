"""Simulation-only historical feedforward and bounded forward RPM trim."""

from collections import deque
from dataclasses import dataclass
import math
from statistics import fmean

from src.config_loader import validate_config

# Signed duty command full scale, RoboClaw packet command 32.
DUTY_FULL_SCALE = 32767


@dataclass(frozen=True)
class RpmDecision:
    """Offline duty intent and the observation supporting it."""

    duty_raw: int
    reason: str
    mean_rpm: float | None = None
    slope_rpm_s: float | None = None


class RpmTargeter:
    """Use a historical map and bounded proportional trim, without hardware access."""

    def __init__(self, control: dict, cpr: int, target_rpm: float):
        """Prepare a single forward-only synthetic target.

        Args:
            control: Validated control configuration.
            cpr: Encoder counts per revolution used by motor telemetry.
            target_rpm: Requested simulated forward speed.

        Raises:
            ValueError: If the target or calibration lies outside the synthetic envelope.
        """
        validate_config("control", control)
        if type(cpr) is not int or cpr <= 0:
            raise ValueError("Invalid encoder scale")
        if type(target_rpm) not in (int, float) or not math.isfinite(target_rpm):
            raise ValueError("Invalid RPM target")
        self.settings = dict(control["rpm_targeting"])
        self.target_rpm = target_rpm
        # The historical map was measured with nominal 2000 CPR. Rescale consistently.
        self.points = tuple((d, rpm * self.settings["historical_cpr"] / cpr)
                            for d, rpm in self.settings["calibration_points"])
        self.band_rpm = max(self.settings["target_abs_rpm"],
                            target_rpm * self.settings["target_rel_percent"] / 100)
        self.max_raw = min(self.settings["simulation_max_pwm_raw"],
                           math.floor(self.points[-1][0] * DUTY_FULL_SCALE / 100))
        self.min_raw = math.ceil(self.points[0][0] * DUTY_FULL_SCALE / 100)
        # Do not extrapolate below breakaway or above the historical map.
        if not self.points[0][1] <= target_rpm <= self.points[-1][1]:
            raise ValueError("Target outside historical RPM map; no extrapolation")
        if target_rpm + self.band_rpm >= self.settings["simulation_max_rpm"]:
            raise ValueError("Target band reaches synthetic overspeed ceiling")
        # Interpolate the bracketing points; reject infeasible feedforward rather than clipping.
        for (d0, r0), (d1, r1) in zip(self.points, self.points[1:]):
            if r0 <= target_rpm <= r1:
                self.feedforward_percent = d0 + (target_rpm - r0) * (d1 - d0) / (r1 - r0)
                break
        raw = max(self.min_raw, round(self.feedforward_percent * DUTY_FULL_SCALE / 100))
        if raw > self.max_raw or self.feedforward_percent * DUTY_FULL_SCALE / 100 > self.max_raw:
            raise ValueError("Feedforward exceeds synthetic duty ceiling")
        self.duty_raw = raw
        self.trim_count = 0
        self._points = deque()
        self._last_ns = None
        self._last_change_ns = None

    def update(self, rpm: float, now_ns: int) -> RpmDecision:
        """Evaluate an accepted forward speed observation while in DRIVE only.

        Args:
            rpm: Filtered controller speed in RPM; already safety-checked by MotorTrial.
            now_ns: Monotonic observation time in nanoseconds.

        Returns:
            A bounded synthetic duty intent and diagnostic reason.

        Raises:
            ValueError: If input is invalid or nonmonotonic.
        """
        if (type(rpm) not in (int, float) or not math.isfinite(rpm)
                or not 0 <= rpm <= self.settings["simulation_max_rpm"]
                or type(now_ns) is not int or now_ns < 0
                or (self._last_ns is not None and now_ns <= self._last_ns)):
            raise ValueError("Invalid RPM observation or clock")
        self._last_ns = now_ns
        if self._last_change_ns is None:
            self._last_change_ns = now_ns
        self._points.append((now_ns, rpm))
        cutoff = now_ns - self.settings["speed_window_s"] * 1e9
        # Retain the last sample before the window edge for actual time coverage.
        while len(self._points) > 1 and self._points[1][0] <= cutoff:
            self._points.popleft()
        if (self._points[0][0] > cutoff or len(self._points) < 3
                or now_ns - self._last_change_ns < self.settings["trim_interval_s"] * 1e9):
            return RpmDecision(self.duty_raw, "Awaiting RPM observation window")
        # Compute a least-squares slope and a time-weighted mean on accepted samples.
        times = [(t - self._points[0][0]) / 1e9 for t, _ in self._points]
        values = [v for _, v in self._points]
        mean_t, mean_v = fmean(times), fmean(values)
        slope = sum((t - mean_t) * (v - mean_v) for t, v in zip(times, values)) / sum(
            (t - mean_t)**2 for t in times)
        mean = sum((b - a) * (u + v) / 2 for a, b, u, v in zip(
            times, times[1:], values, values[1:])) / times[-1]
        error = self.target_rpm - mean
        if abs(slope) > self.settings["max_slope_rpm_s"]:
            return RpmDecision(self.duty_raw, "Trim deferred: speed changing", mean, slope)
        if abs(error) <= self.band_rpm:
            return RpmDecision(self.duty_raw, "Within target band; not a plateau certificate", mean, slope)
        # Bound each adjustment in raw units and never leave the historical duty interval.
        max_step = math.floor(self.settings["max_trim_percent"] * DUTY_FULL_SCALE / 100)
        step = round(error * self.settings["trim_gain_percent_per_rpm"] * DUTY_FULL_SCALE / 100)
        step = min(max_step, max(-max_step, step))
        proposed = min(self.max_raw, max(self.min_raw, self.duty_raw + step))
        if proposed == self.duty_raw:
            return RpmDecision(self.duty_raw, "Trim limited by synthetic duty bounds", mean, slope)
        self.duty_raw = proposed
        self.trim_count += 1
        self._last_change_ns = now_ns
        # Do not mix data from before and after a command adjustment.
        self._points.clear()
        return RpmDecision(self.duty_raw, "Bounded synthetic RPM trim", mean, slope)
