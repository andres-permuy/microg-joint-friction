"""Summarize signed current on a validated speed plateau, without inferring friction."""

from dataclasses import dataclass
from math import isfinite
from statistics import fmean, stdev


@dataclass(frozen=True)
class CurrentObservation:
    """Host read timestamp and signed controller current; fresh is not sensor independence."""

    time_s: float
    current_a: float
    fresh: bool = True


def summarize_current(observations: list[CurrentObservation], start_s: float,
                      end_s: float, max_gap_s: float, nominal_kt: float) -> dict:
    """Describe unique fresh reads within a plateau and their coverage.

    Args:
        observations: Ordered controller readings on the plateau's host clock.
        start_s, end_s: Inclusive bounds of the completed measurement window.
        max_gap_s: Maximum allowed gap, including the two window edges.
        nominal_kt: Manufacturer torque constant, used only for a signed proxy.

    Returns:
        Descriptive statistics, coverage and an explicitly uncalibrated torque proxy.
        No friction torque or independent sample count is inferred.

    Raises:
        ValueError: Invalid inputs or conflicting fresh reads at the same time.
    """
    numbers = (start_s, end_s, max_gap_s, nominal_kt)
    if (any(type(x) not in (int, float) or not isfinite(x) for x in numbers)
            or start_s < 0 or end_s <= start_s or max_gap_s <= 0 or nominal_kt <= 0):
        raise ValueError("Invalid current analysis window or scale")
    points = []
    cached = duplicates = 0
    previous = None
    for obs in observations:
        if (type(obs.fresh) is not bool or type(obs.time_s) not in (int, float)
                or not isfinite(obs.time_s) or obs.time_s < 0
                or type(obs.current_a) not in (int, float) or not isfinite(obs.current_a)):
            raise ValueError("Malformed current observation")
        if not obs.fresh:
            cached += int(start_s <= obs.time_s <= end_s)
            continue
        if previous is not None and obs.time_s < previous.time_s:
            raise ValueError("Fresh current timestamps are out of order")
        if previous is not None and obs.time_s == previous.time_s:
            if obs.current_a != previous.current_a:
                raise ValueError("Conflicting current at identical fresh timestamp")
            duplicates += int(start_s <= obs.time_s <= end_s)
            continue
        previous = obs
        if start_s <= obs.time_s <= end_s:
            points.append(obs)

    times = [p.time_s for p in points]
    values = [p.current_a for p in points]
    n = len(values)
    edges = [start_s, *times, end_s]
    largest_gap = max(b-a for a,b in zip(edges, edges[1:]))
    covered = n >= 2 and largest_gap <= max_gap_s + 1e-12
    mean = fmean(values) if n else None
    return {
        "fresh_reads": n, "cached_rows_in_window": cached,
        "duplicate_fresh_rows_in_window": duplicates,
        "first_read_s": times[0] if n else None,
        "last_read_s": times[-1] if n else None,
        "read_span_s": times[-1]-times[0] if n else 0.0,
        "max_gap_including_edges_s": largest_gap,
        "coverage_pass": covered,
        "mean_reported_current_a": mean,
        "sd_reported_current_a": stdev(values) if n > 1 else None,
        "min_reported_current_a": min(values) if n else None,
        "max_reported_current_a": max(values) if n else None,
        "negative_reads": sum(v < 0 for v in values),
        "zero_reads": sum(v == 0 for v in values),
        "positive_reads": sum(v > 0 for v in values),
        "nominal_signed_electromagnetic_torque_proxy_nm": nominal_kt*mean if covered else None,
        "current_calibrated": False, "independent_samples_verified": False,
        "friction_torque_nm": None,
    }
