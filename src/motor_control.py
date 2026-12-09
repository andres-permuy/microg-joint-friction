"""Offline trial state machine. No SDK commands, USB connections or actuation."""

from copy import deepcopy
from dataclasses import dataclass
from enum import Enum

from src.roboclaw_interface import MotorFrame, RoboClawInterface
from src.safety import MotorSafety, SafetyViolation
from src.rpm_targeting import RpmTargeter


class TrialState(str, Enum):
    """Distinguish the release transient from a coast candidate and standstill."""

    PREFLIGHT = "preflight"
    DRIVE = "drive"
    RELEASE = "release"
    COAST_CANDIDATE = "coast_candidate"
    COMPLETE = "complete"
    FAULT = "fault"


@dataclass(frozen=True)
class TrialDecision:
    """An offline decision only; never dispatch this object to a real motor."""

    state: TrialState
    simulated_duty_raw: int
    reason: str
    mean_rpm: float | None = None
    slope_rpm_s: float | None = None


class MotorTrial:
    """Evaluate the Phase 5A lifecycle using synthetic or recorded frames only."""

    def __init__(self, hardware: dict, calibration: dict, control: dict,
                 configuration_readback: dict, *, target_rpm: float | None = None):
        """Construct a new, non-rearmable simulated trial.

        Args:
            hardware: Hardware configuration, motion disabled.
            calibration: Measurement calibration configuration.
            control: Simulation-only parameters.
            configuration_readback: Actual or synthetic controller settings mapping.
            target_rpm: Optional RPM target for a synthetic feedback trial.

        Raises:
            RuntimeError: If the configuration does not match the expected baseline.
        """
        # Preserve the fixed-duty defaults; apply the separate envelope only to RPM trials.
        self.safety = MotorSafety(hardware, calibration, control)
        self.targeter = None
        if target_rpm is not None:
            self.targeter = RpmTargeter(control, self.safety.telemetry.cpr, target_rpm)
            control = deepcopy(control)
            rpm = control["rpm_targeting"]
            control["simulation"].update(max_pwm_raw=rpm["simulation_max_pwm_raw"],
                                         max_rpm=rpm["simulation_max_rpm"],
                                         drive_duration_s=rpm["simulation_drive_duration_s"])
            self.safety = MotorSafety(hardware, calibration, control)
        # Reuse the established baseline checker; do not open its connection.
        RoboClawInterface(hardware).require_configuration(configuration_readback)
        self.settings = dict(control["simulation"])
        self.state = TrialState.PREFLIGHT
        self._entered_ns = None
        self._last_now_ns = None
        self._previous = None
        self._dwell_start_ns = None
        self._fault_reason = ""

    def _transition(self, state: TrialState, now_ns: int, reason: str) -> TrialDecision:
        """Record a transition and reset the observation window.

        Args:
            state: New simulated trial state.
            now_ns: Current monotonic time.
            reason: Diagnostic explanation of the transition.

        Returns:
            The new decision, containing only a simulated duty intent.
        """
        self.state = state
        self._entered_ns = now_ns
        self._dwell_start_ns = None
        if state == TrialState.FAULT:
            self._fault_reason = reason
        duty = 0
        if state == TrialState.DRIVE:
            duty = self.targeter.duty_raw if self.targeter else self.settings["duty_raw"]
        return TrialDecision(state, duty, reason)

    def step(self, frame: MotorFrame | None, now_ns: int, *,
             release_requested: bool = False, abort_requested: bool = False) -> TrialDecision:
        """Advance the simulated lifecycle by one observation.

        Args:
            frame: Current telemetry, or None for a failed/missing acquisition.
            now_ns: Current host monotonic time in nanoseconds.
            release_requested: End simulated drive before the duration expires.
            abort_requested: Latch a fault and request zero simulated duty.

        Returns:
            A state decision. Zero intent is not proof of physical stopping.
        """
        # Terminal states cannot be rearmed. Abort takes precedence over telemetry.
        if self.state == TrialState.FAULT:
            return TrialDecision(self.state, 0, self._fault_reason)
        if self.state == TrialState.COMPLETE:
            return TrialDecision(self.state, 0, "Trial already complete")
        if abort_requested:
            return self._transition(TrialState.FAULT, now_ns, "Operator abort")
        if frame is None:
            return self._transition(TrialState.FAULT, now_ns, "Missing telemetry")
        if type(now_ns) is not int or (self._last_now_ns is not None and now_ns <= self._last_now_ns):
            return self._transition(TrialState.FAULT, now_ns, "Nonmonotonic host clock")
        self._last_now_ns = now_ns
        if self._entered_ns is None:
            self._entered_ns = now_ns
        try:
            measured = self.safety.check(frame, self._previous, now_ns)
        except (SafetyViolation, TypeError, ValueError, AttributeError) as exc:
            return self._transition(TrialState.FAULT, now_ns, str(exc))
        self._previous = frame

        # Dwell is evaluated from accepted observations, never from missing samples.
        zero_output = self.safety.idle_output(frame)
        stationary = (zero_output and frame.speed_raw == 0
                      and measured.encoder_delta_counts == 0)
        elapsed = (now_ns - self._entered_ns) / 1e9
        if self.state == TrialState.PREFLIGHT:
            if not zero_output or frame.speed_raw != 0 or measured.encoder_delta_counts not in (None, 0):
                return self._transition(TrialState.FAULT, now_ns, "Unexpected preflight motion/output")
            if elapsed >= self.settings["preflight_timeout_s"]:
                return self._transition(TrialState.FAULT, now_ns, "Preflight timeout")
            if release_requested:
                return self._transition(TrialState.FAULT, now_ns, "Release requested before drive")
            condition, dwell = stationary, self.settings["stationary_dwell_s"]
            target, reason = TrialState.DRIVE, "Stationary simulated preflight accepted"
        elif self.state == TrialState.DRIVE:
            if release_requested or elapsed >= self.settings["drive_duration_s"]:
                return self._transition(TrialState.RELEASE, now_ns, "Zero simulated duty requested")
            if self.targeter is not None:
                try:
                    # The preceding safety check accepts only forward controller speed.
                    rpm = frame.speed_raw * 60 / self.safety.telemetry.cpr
                    decision = self.targeter.update(rpm, frame.host_end_ns)
                except ValueError as exc:
                    return self._transition(TrialState.FAULT, now_ns, str(exc))
                return TrialDecision(self.state, decision.duty_raw, decision.reason,
                                     decision.mean_rpm, decision.slope_rpm_s)
            return TrialDecision(self.state, self.settings["duty_raw"], "Simulated drive")
        elif self.state == TrialState.RELEASE:
            if elapsed >= self.settings["release_timeout_s"]:
                return self._transition(TrialState.FAULT, now_ns, "Release timeout; standstill unverified")
            condition, dwell = zero_output, self.settings["freewheel_dwell_s"]
            target, reason = TrialState.COAST_CANDIDATE, "Zero-drive indicators sustained; passive coast not proven"
        else:  # COAST_CANDIDATE
            if not zero_output:
                return self._transition(TrialState.FAULT, now_ns, "Zero-drive indicators lost during coast")
            if elapsed >= self.settings["coast_timeout_s"]:
                return self._transition(TrialState.FAULT, now_ns, "Coast timeout; standstill unverified")
            condition, dwell = stationary, self.settings["stationary_dwell_s"]
            target, reason = TrialState.COMPLETE, "Sustained simulated standstill"

        # Reset a dwell whenever its conditions cease to be true.
        if not condition:
            self._dwell_start_ns = None
        elif self._dwell_start_ns is None:
            self._dwell_start_ns = now_ns
        elif now_ns - self._dwell_start_ns >= dwell * 1e9:
            return self._transition(target, now_ns, reason)
        return TrialDecision(self.state, 0, "Waiting for observation window")
