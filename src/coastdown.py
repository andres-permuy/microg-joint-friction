"""Offline release/coast evidence assessment, not a physical freewheel test."""

from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class ReleaseSample:
    """One recorded post-release observation, on the recorder's time base."""

    time_s: float
    encoder_count: int
    speed_rpm: float
    pwm_raw: int
    current_a: float
    bus_voltage_v: float
    status_raw: int
    electrical_fresh: bool
    gap_detected: bool = False


def assess_release(samples: list[ReleaseSample], hardware: dict, control: dict) -> dict:
    """Identify observed zero output, sustained coast indicators and standstill.

    Args:
        samples: Consecutive observations starting at the first release row.
        hardware: Hardware configuration providing electrical guards.
        control: Existing simulation dwell durations, reused as audit criteria.

    Returns:
        Evidence summary with times relative to first recorded release row.
        No outcome establishes physical passivity or authorizes motion.

    Raises:
        ValueError: If the recording is empty or contains malformed observations.
    """
    if not samples:
        raise ValueError("No release observations")
    limits = hardware["safety"]
    settings = control["simulation"]
    gap = limits["max_telemetry_gap_s"]
    idle = hardware["roboclaw"]["expected_idle_status"]
    t0 = samples[0].time_s
    result = dict(outcome="incomplete", reason="Recording ended before confirmed standstill",
                  release_row_count=len(samples), audited_duration_s=None,
                  first_zero_pwm_s=None, coast_candidate_s=None, coast_candidate_rpm=None,
                  standstill_observed_s=None, standstill_confirmed_s=None,
                  fresh_electrical_rows=0, last_rpm=None, last_pwm_raw=None,
                  first_negative_speed_rpm=None, first_negative_speed_s=None,
                  passive_coast_verified=False)
    zero_since = stationary_since = last_electrical = None
    previous = None
    zero_evidence = False
    # Use only new electrical observations to establish or confirm the dwell.
    for sample in samples:
        if (not all(isfinite(x) for x in (sample.time_s, sample.speed_rpm,
                                           sample.current_a, sample.bus_voltage_v))
                or type(sample.encoder_count) is not int
                or not -(2**31) <= sample.encoder_count < 2**32
                or type(sample.pwm_raw) is not int or type(sample.status_raw) is not int
                or type(sample.electrical_fresh) is not bool
                or type(sample.gap_detected) is not bool):
            raise ValueError("Malformed release observation")
        t = sample.time_s
        result.update(audited_duration_s=t-t0, last_rpm=sample.speed_rpm,
                      last_pwm_raw=sample.pwm_raw)
        if (sample.gap_detected or (previous is not None and
                not 0 < t-previous.time_s <= gap)):
            result.update(outcome="rejected", reason="Gap or nonmonotonic row time")
            break
        # Check gaps before accepting a new read, including a late fresh read.
        if ((last_electrical is None and t-t0 > gap) or
                (last_electrical is not None and t-last_electrical > gap)):
            result.update(outcome="rejected", reason="Electrical observations stale")
            break
        if sample.electrical_fresh:
            result["fresh_electrical_rows"] += 1
            # Historical rows do not carry individual raw transaction windows.
            last_electrical = t
            if (sample.status_raw not in (idle, idle & ~0x01000000)
                    or not limits["min_bus_voltage_v"] <= sample.bus_voltage_v <= limits["max_bus_voltage_v"]
                    or not -limits["regen_current_limit_a"] <= sample.current_a <= limits["motor_current_limit_a"]):
                result.update(outcome="rejected", reason="Electrical/status guard violation")
                break
            zero_evidence = (sample.pwm_raw == 0 and sample.status_raw == idle
                             and abs(sample.current_a) <= limits["idle_current_tolerance_a"])
            if sample.pwm_raw == 0 and result["first_zero_pwm_s"] is None:
                result["first_zero_pwm_s"] = t-t0
            if not zero_evidence:
                zero_since = None
                if result["coast_candidate_s"] is not None:
                    result.update(outcome="rejected", reason="Zero-drive indicators lost")
                    break
            elif zero_since is None:
                zero_since = t
            elif (result["coast_candidate_s"] is None and
                  t-zero_since >= settings["freewheel_dwell_s"]):
                result.update(coast_candidate_s=t-t0, coast_candidate_rpm=sample.speed_rpm)
        if sample.speed_rpm < 0:
            result.update(outcome="rejected", reason="Unexpected reverse speed in forward trial",
                          first_negative_speed_rpm=sample.speed_rpm, first_negative_speed_s=t-t0)
            break
        # A stationary speed report alone is insufficient; count must remain stable.
        stationary = (result["coast_candidate_s"] is not None and zero_evidence
                      and previous is not None and sample.speed_rpm == 0
                      and (sample.encoder_count-previous.encoder_count) % 2**32 == 0)
        if not stationary:
            stationary_since = None
        elif stationary_since is None:
            stationary_since = t
        elif sample.electrical_fresh and t-stationary_since >= settings["stationary_dwell_s"]:
            result.update(outcome="indicators_complete", reason="Sustained recorded zero-drive and standstill indicators",
                          standstill_observed_s=stationary_since-t0, standstill_confirmed_s=t-t0)
            break
        previous = sample
    return result
