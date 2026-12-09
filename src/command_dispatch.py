"""Mock-only command lifecycle; no physical driver or live command entry point."""

from dataclasses import dataclass
from typing import Callable

from src.config_loader import validate_config
from src.motor_control import MotorTrial, TrialDecision, TrialState
from src.roboclaw_interface import MotorFrame


@dataclass(frozen=True)
class CommandEvent:
    """Timestamped mock request outcome; acknowledgement does not prove motion state."""

    duty_raw: int
    request_ns: int
    response_ns: int
    acknowledged: bool
    within_budget: bool
    reason: str


class SimulatedCommandSession:
    """Exercise command dispatch and failure handling using a synthetic transport only."""

    def __init__(self, trial: MotorTrial, control: dict,
                 mock_send: Callable[[int], bool], clock_ns: Callable[[], int]):
        """Create a single-use mock command session.

        Args:
            trial: Simulation-only motor trial in preflight.
            control: Validated simulation configuration.
            mock_send: Synthetic command responder, never a physical SDK method.
            clock_ns: Synthetic monotonic clock, shared with the supplied frames.
        """
        # Reject incompatible timings and already-started trials.
        validate_config("control", control)
        if trial.state != TrialState.PREFLIGHT:
            raise ValueError("A simulated trial in preflight is required")
        settings = control["command_dispatch"]
        self.refresh_ns = round(settings["refresh_interval_s"] * 1e9)
        self.budget_ns = round(settings["acknowledgement_budget_s"] * 1e9)
        if not 0 < self.budget_ns < self.refresh_ns:
            raise ValueError("Invalid dispatch timing resolution")
        if self.refresh_ns >= trial.safety.limits["max_telemetry_gap_s"] * 1e9:
            raise ValueError("Refresh interval must be shorter than telemetry gap limit")
        self.trial = trial
        self._send = mock_send
        self._clock = clock_ns
        self._events: list[CommandEvent] = []
        self._last_accepted: CommandEvent | None = None
        self._fault: TrialDecision | None = None

    @property
    def events(self) -> tuple[CommandEvent, ...]:
        """Return the recorded mock command transactions without exposing mutable history."""
        return tuple(self._events)

    def _dispatch(self, duty: int, reason: str) -> bool:
        """Attempt one mock command and retain its acknowledgement evidence.

        Args:
            duty: Requested synthetic raw duty.
            reason: Explanation of the request.

        Returns:
            True only for a successful response within the mock timing budget.
        """
        # Record even failed or late acknowledgements; never infer physical output.
        start = self._clock()
        acknowledged = False
        try:
            reply = self._send(duty)
            acknowledged = reply is True
            if not acknowledged:
                reason += f"; rejected reply {reply!r}"
        except (Exception, KeyboardInterrupt) as exc:
            reason += f"; {type(exc).__name__}: {exc}"
        end = self._clock()
        within_budget = 0 <= end - start <= self.budget_ns
        if not within_budget:
            reason += "; acknowledgement timing budget exceeded"
        event = CommandEvent(duty, start, end, acknowledged, within_budget, reason)
        self._events.append(event)
        if acknowledged and within_budget:
            self._last_accepted = event
            return True
        return False

    def _latch_fault(self, reason: str) -> TrialDecision:
        """Latch a fault and attempt one separate best-effort mock zero command.

        Args:
            reason: Fault description retained for every subsequent step.

        Returns:
            Terminal fault decision, with no implied confirmation of standstill.
        """
        # Latch before the zero attempt; never issue another nonzero request.
        self._fault = TrialDecision(TrialState.FAULT, 0, reason)
        try:
            self.trial.step(None, self._clock(), abort_requested=True)
        except (Exception, KeyboardInterrupt) as exc:
            reason += f"; trial abort raised {type(exc).__name__}: {exc}"
            self._fault = TrialDecision(TrialState.FAULT, 0, reason)
        if not self._dispatch(0, "Fault fallback zero request"):
            self._fault = TrialDecision(TrialState.FAULT, 0,
                                        reason + "; fallback zero unacknowledged or late")
        return self._fault

    def step(self, frame: MotorFrame | None, *, release_requested: bool = False,
             abort_requested: bool = False) -> TrialDecision:
        """Evaluate telemetry and dispatch only the resulting simulated command intent.

        Args:
            frame: Synthetic telemetry, or None if acquisition failed.
            release_requested: Request normal release.
            abort_requested: Request terminal fault handling.

        Returns:
            Current trial decision, including dispatch faults if encountered.
        """
        # Terminal states cannot restart or trigger further command transactions.
        if self._fault is not None:
            return self._fault
        try:
            decision = self.trial.step(frame, self._clock(), release_requested=release_requested,
                                       abort_requested=abort_requested)
        except (Exception, KeyboardInterrupt) as exc:
            return self._latch_fault(f"Trial evaluation failed: {type(exc).__name__}: {exc}")
        if decision.state == TrialState.FAULT:
            return self._latch_fault(decision.reason)
        if decision.state == TrialState.PREFLIGHT:
            return decision

        # Refresh nonzero drive only; do not send positive duty in any later state.
        duty = decision.simulated_duty_raw
        if decision.state == TrialState.DRIVE:
            ceiling = self.trial.settings["max_pwm_raw"]
            if type(duty) is not int or not 0 < duty <= ceiling:
                return self._latch_fault("Invalid simulated drive intent")
            previous = self._last_accepted
            changed = previous is None or previous.duty_raw != duty
            due = previous is None or self._clock() - previous.request_ns >= self.refresh_ns
            if (changed or due) and not self._dispatch(duty, "Drive request or refresh"):
                return self._latch_fault("Simulated drive acknowledgement failed")
        elif decision.state == TrialState.RELEASE:
            # Release once immediately; keep observing actual PWM via the trial.
            if self._last_accepted is None or self._last_accepted.duty_raw != 0:
                if not self._dispatch(0, "Normal release request"):
                    return self._latch_fault("Simulated release acknowledgement failed")
        elif self._last_accepted is None or self._last_accepted.duty_raw != 0:
            # Never accept coast or completion without an acknowledged zero request.
            return self._latch_fault("Missing acknowledged release")
        return decision
