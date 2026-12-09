"""Reconstruct signed encoder motion and local derivatives without motor access."""

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from math import isfinite, pi, sqrt
from statistics import fmean

from src.config_loader import validate_config


@dataclass(frozen=True)
class EncoderObservation:
    """Raw count on a single recorder's time base, with an explicit gap flag."""

    time_s: float
    count: int
    gap_detected: bool = False


@dataclass(frozen=True)
class TrajectoryPoint:
    """A relative angle and interval-average speed within one contiguous segment."""

    time_s: float
    count: int
    segment: int
    angle_rad: float
    interval_rpm: float | None


@dataclass(frozen=True)
class LocalMotion:
    """Local quadratic angle-fit result; not proof of mechanical-only loss."""

    time_s: float
    segment: int
    omega_rad_s: float
    alpha_rad_s2: float
    position_rmse_rad: float
    samples: int
    span_s: float


def reconstruct(observations: list[EncoderObservation], cpr: int,
                max_gap_s: float) -> list[TrajectoryPoint]:
    """Unwrap counts within continuous segments and preserve signed displacement.

    A flagged or excessive gap starts a new relative-angle origin. No velocity
    is inferred across it. Reject ambiguous register jumps or invalid time bases.
    """
    if (type(cpr) is not int or cpr <= 0 or type(max_gap_s) not in (int, float)
            or not isfinite(max_gap_s) or max_gap_s <= 0):
        raise ValueError("Invalid encoder scale or maximum gap")
    if not observations:
        raise ValueError("No encoder observations")
    modulus = 2**32
    scale = 2*pi/cpr
    segment, cumulative = 0, 0
    previous = None
    points = []
    for row in observations:
        if (type(row.time_s) not in (int, float) or not isfinite(row.time_s)
                or type(row.count) is not int or not -modulus//2 <= row.count < modulus
                or type(row.gap_detected) is not bool):
            raise ValueError("Invalid encoder observation")
        rpm = None
        if previous is not None:
            dt = row.time_s - previous.time_s
            if dt <= 0:
                raise ValueError("Encoder timestamps must strictly increase")
            if row.gap_detected or dt > max_gap_s:
                # A discontinuity must never be bridged by a derivative window.
                segment += 1
                cumulative = 0
            else:
                delta = (row.count-previous.count+modulus//2) % modulus-modulus//2
                if delta == -modulus//2:
                    raise ValueError("Ambiguous half-register displacement")
                cumulative += delta
                rpm = delta*60/(cpr*dt)
        points.append(TrajectoryPoint(row.time_s, row.count, segment, cumulative*scale, rpm))
        previous = row
    return points


def _quadratic(times: list[float], angles: list[float], center: float,
               half_window: float) -> tuple[float, float, float]:
    """Fit angle in scaled time using orthogonalized constant/linear/quadratic terms."""
    x = [(t-center)/half_window for t in times]
    y = [a-angles[0] for a in angles]
    mx, my = fmean(x), fmean(y)
    x2 = [v*v for v in x]
    mx2 = fmean(x2)
    u = [v-mx for v in x]
    norm = sum(v*v for v in u)
    if norm <= 1e-14:
        raise ValueError("Degenerate time window")
    projection = sum(a*(b-mx2) for a,b in zip(u,x2))/norm
    q = [b-mx2-projection*a for a,b in zip(u,x2)]
    qnorm = sum(v*v for v in q)
    if qnorm <= 1e-14:
        raise ValueError("Degenerate quadratic window")
    c = sum(a*(b-my) for a,b in zip(q,y))/qnorm
    b = sum(a*(v-my) for a,v in zip(u,y))/norm - c*projection
    a = my-b*mx-c*mx2
    rmse = sqrt(fmean((v-(a+b*t+c*t*t))**2 for t,v in zip(x,y)))
    return b/half_window, 2*c/half_window**2, rmse


def local_motion(points: list[TrajectoryPoint], analysis: dict) -> list[LocalMotion]:
    """Fit centered local angle quadratics on actual, nonuniform sample times.

    Only sufficiently populated, two-sided windows within one segment qualify.
    The returned signed velocity and acceleration are not clipped or rectified.
    """
    validate_config("analysis", analysis)
    cfg = analysis["trajectory"]
    h = cfg["window_s"]/2
    coverage = cfg["min_coverage_fraction"]*h
    times = [p.time_s for p in points]
    if any(not isfinite(p.time_s) or not isfinite(p.angle_rad) for p in points):
        raise ValueError("Nonfinite trajectory")
    if any(b <= a for a,b in zip(times,times[1:])):
        raise ValueError("Nonmonotonic trajectory")
    estimates = []
    for p in points:
        lo, hi = bisect_left(times,p.time_s-h), bisect_right(times,p.time_s+h)
        window = points[lo:hi]
        if (len(window) < cfg["min_samples"] or window[0].segment != p.segment
                or any(v.segment != p.segment for v in window)
                or p.time_s-window[0].time_s < coverage
                or window[-1].time_s-p.time_s < coverage
                or any(b.time_s-a.time_s > cfg["max_gap_s"] for a,b in zip(window,window[1:]))):
            continue
        omega, alpha, rmse = _quadratic([v.time_s for v in window],
                                       [v.angle_rad for v in window],p.time_s,h)
        estimates.append(LocalMotion(p.time_s,p.segment,omega,alpha,rmse,len(window),
                                     window[-1].time_s-window[0].time_s))
    return estimates
