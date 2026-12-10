"""Offline Coulomb-plus-viscous identification from continuous encoder positions."""

from dataclasses import dataclass
from math import exp, expm1, isfinite, pi, sqrt
from statistics import fmean

from src.config_loader import validate_config
from src.trajectory import TrajectoryPoint, local_motion


@dataclass(frozen=True)
class FrictionFit:
    """Provisional fit of normalized moving losses; not proof of passivity."""

    coulomb_rad_s2: float
    viscous_per_s: float
    initial_omega_rad_s: float
    initial_angle_rad: float
    position_rmse_rad: float
    duration_s: float
    samples: int
    speed_span_rpm: float
    boundary_hit: bool
    total_inertia_kg_m2: float | None
    equivalent_coulomb_nm: float | None
    equivalent_viscous_nm_s_rad: float | None


def total_inertia(calibration: dict, analysis: dict) -> float | None:
    """Combine external assembly estimate and nominal rotor; preserve missing inertia."""
    validate_config("calibration", calibration)
    validate_config("analysis", analysis)
    external = calibration["motor"]["flywheel_inertia_kg_m2"]
    return None if external is None else external + analysis["friction"]["nominal_rotor_inertia_kg_m2"]


def _basis(t: float, b: float) -> tuple[float, float]:
    """Stable analytic integrals of the exponential velocity solution."""
    x = b*t
    if abs(x) < 1e-4:
        return (t*(1-x/2+x*x/6-x**3/24),
                t*t*(0.5-x/6+x*x/24-x**3/120))
    f = -expm1(-x)/b
    return f, (t-f)/b


def _profile(times: list[float], angles: list[float], b: float):
    """Fit offset, initial speed and nonnegative Coulomb term for fixed b."""
    basis = [_basis(t,b) for t in times]
    f,g = zip(*basis)
    mf,mg,my = fmean(f),fmean(g),fmean(angles)
    u = [v-mf for v in f]
    w = [v-mg for v in g]
    y = [v-my for v in angles]
    uu = sum(v*v for v in u)
    if uu <= 0:
        return None
    # Orthogonalize the second basis to avoid subtracting nearly equal determinants.
    k = sum(a*c for a,c in zip(u,w))/uu
    q = [c-k*a for a,c in zip(u,w)]
    qq = sum(v*v for v in q)
    if qq <= 1e-24:
        return None
    c = max(0.0,-sum(a*z for a,z in zip(q,y))/qq)
    v = sum(a*(z+c*h) for a,z,h in zip(u,y,w))/uu
    offset = my-v*mf+c*mg
    end_v = v*exp(-b*times[-1])-c*basis[-1][0]
    # Do not extend the moving-only model into reversal or standstill.
    if v <= 0 or end_v <= 0:
        return None
    sse = sum((z-offset-v*a+c*h)**2 for z,a,h in zip(angles,f,g))
    return sse,c,v,offset


def fit_coulomb_viscous(points: list[TrajectoryPoint], analysis: dict,
                        calibration: dict) -> FrictionFit:
    """Fit position on one forward moving segment with actual nonuniform times.

    Raises ValueError when provisional coverage or positive-motion criteria fail.
    Fits normalized coefficients without assuming electrically passive behavior.
    """
    validate_config("analysis", analysis)
    cfg = analysis["friction"]
    inertia = total_inertia(calibration, analysis)
    if len(points) < cfg["min_samples"]:
        raise ValueError("Insufficient position samples")
    times = [p.time_s-points[0].time_s for p in points]
    angles = [p.angle_rad-points[0].angle_rad for p in points]
    if any(not isfinite(v) for v in times+angles):
        raise ValueError("Nonfinite position or time")
    if any(p.segment != points[0].segment for p in points) or any(
            not 0 < t-s <= analysis["trajectory"]["max_gap_s"] for s,t in zip(times,times[1:])):
        raise ValueError("Position segment contains a discontinuity")
    if times[-1] < cfg["min_duration_s"]:
        raise ValueError("Insufficient moving duration")
    motion = local_motion(points,analysis)
    rpm = [m.omega_rad_s*60/(2*pi) for m in motion]
    if not rpm or min(rpm) < analysis["trajectory"]["min_rpm"]:
        raise ValueError("Insufficient forward moving-window support")
    speed_span = max(rpm)-min(rpm)
    if speed_span < cfg["min_speed_span_rpm"]:
        raise ValueError("Insufficient speed span")
    # Profile the exact position model over b, then refine the best grid interval.
    upper = cfg["max_viscous_per_s"]
    def evaluate(b):
        result = _profile(times,angles,b)
        return (float("inf") if result is None else result[0],b,result)
    grid = [evaluate(upper*i/100) for i in range(101)]
    best = min(grid,key=lambda item:item[0])
    if best[2] is None:
        raise ValueError("No feasible positive-motion fit")
    lo,hi = max(0,best[1]-upper/100),min(upper,best[1]+upper/100)
    for _ in range(32):
        a,b = lo+(hi-lo)/3,hi-(hi-lo)/3
        left,right = evaluate(a),evaluate(b)
        best = min((best,left,right),key=lambda item:item[0])
        if left[0] <= right[0]:
            hi = b
        else:
            lo = a
    sse,b,result = best
    _,c,v,offset = result
    return FrictionFit(c,b,v,offset+points[0].angle_rad,sqrt(sse/len(points)),
                       times[-1],len(points),speed_span,
                       c <= 1e-10 or b <= 1e-8 or b >= upper-1e-8,
                       inertia,None if inertia is None else c*inertia,
                       None if inertia is None else b*inertia)
