"""Offline fixed-exponent moving Stribeck identification from encoder positions."""

from dataclasses import dataclass
from itertools import combinations
from math import ceil, exp, isfinite, pi, sqrt
from statistics import fmean

from src.friction import fit_coulomb_viscous
from src.trajectory import TrajectoryPoint, local_motion
from src.config_loader import validate_config


@dataclass(frozen=True)
class StribeckFit:
    """Exploratory normalized loss coefficients and conditional torque scaling."""

    coulomb_rad_s2: float
    excess_rad_s2: float
    viscous_per_s: float
    transition_rad_s: float
    exponent: int
    initial_omega_rad_s: float
    initial_angle_rad: float
    position_rmse_rad: float
    baseline_rmse_rad: float
    relative_rmse_improvement: float
    observed_min_rad_s: float
    observed_max_rad_s: float
    samples: int
    duration_s: float
    starts: int
    converged: bool
    boundary_hit: bool
    transition_covered: bool
    interpretation_flags: tuple[str, ...]
    total_inertia_kg_m2: float | None
    equivalent_coulomb_nm: float | None
    equivalent_excess_nm: float | None
    equivalent_low_speed_limit_nm: float | None
    equivalent_viscous_nm_s_rad: float | None


def normalized_loss(omega: float, c: float, excess: float, b: float,
                    transition: float) -> float:
    """Return forward moving loss per inertia, not a static friction law."""
    if (any(not isfinite(v) for v in (omega, c, excess, b, transition))
            or omega <= 0 or min(c, excess, b) < 0 or transition <= 0):
        raise ValueError("Invalid forward moving-model parameters")
    return c + excess*exp(-(omega/transition)**2) + b*omega


def _integrate(times: list[float], x: list[float], step: float) -> list[float] | None:
    """Integrate dimensionless position and velocity using bounded-step RK4."""
    c, d, b, w, v = x
    def a(speed):
        return -c-d*exp(-(speed/w)**2)-b*speed
    angle = 0.0
    positions = [angle]
    for t0, t1 in zip(times, times[1:]):
        n = max(1, ceil((t1-t0)/step))
        h = (t1-t0)/n
        for _ in range(n):
            k1 = a(v)
            v2 = v+h*k1/2
            k2 = a(v2)
            v3 = v+h*k2/2
            k3 = a(v3)
            v4 = v+h*k3
            k4 = a(v4)
            end = v+h*(k1+2*k2+2*k3+k4)/6
            if min(v, v2, v3, v4, end) <= 0 or not isfinite(end):
                return None
            angle += h*(v+2*v2+2*v3+v4)/6
            v = end
        positions.append(angle)
    return positions


def _solve(matrix: list[list[float]], rhs: list[float]) -> list[float] | None:
    """Solve a small linear system with partial pivoting; reject singular systems."""
    n = len(rhs)
    a = [row[:] + [v] for row, v in zip(matrix, rhs)]
    for i in range(n):
        pivot = max(range(i,n), key=lambda j: abs(a[j][i]))
        if abs(a[pivot][i]) < 1e-20:
            return None
        a[i], a[pivot] = a[pivot], a[i]
        divisor = a[i][i]
        a[i] = [v/divisor for v in a[i]]
        for j in range(n):
            if j != i:
                factor = a[j][i]
                a[j] = [v-factor*w for v,w in zip(a[j],a[i])]
    result = [row[-1] for row in a]
    return result if all(isfinite(v) for v in result) else None


def _seed(speeds: list[float], losses: list[float], transition: float) -> list[float]:
    """Find a nonnegative linear derivative seed at a fixed transition speed."""
    cols = [[1.0]*len(speeds), [exp(-(v/transition)**2) for v in speeds], speeds]
    best = sum(v*v for v in losses), [0.0]*3
    for size in range(1,4):
        for subset in combinations(range(3),size):
            vectors = [cols[i] for i in subset]
            gram = [[sum(a*b for a,b in zip(u,v)) for v in vectors] for u in vectors]
            rhs = [sum(a*b for a,b in zip(u,losses)) for u in vectors]
            values = _solve(gram,rhs)
            if values is None or min(values) < 0:
                continue
            x = [0.0]*3
            for i,v in zip(subset,values):
                x[i] = v
            sse = sum((y-sum(x[j]*cols[j][i] for j in range(3)))**2
                      for i,y in enumerate(losses))
            if sse < best[0]:
                best = sse,x
    return best[1]


def _refine(seed: list[float], bounds: list[tuple[float,float]], evaluate,
            iterations: int):
    """Refine a bounded seed using damped finite-difference least squares."""
    def clip(x):
        return [min(hi,max(lo,v)) for v,(lo,hi) in zip(x,bounds)]
    x = clip(seed)
    result = evaluate(x)
    if result is None:
        return None
    damping = 1e-3
    converged = False
    for _ in range(iterations):
        sse, residual, _ = result
        cols = []
        for j,(lo,hi) in enumerate(bounds):
            h = 1e-5*max(1,abs(x[j]))
            plus,minus = x[:],x[:]
            plus[j],minus[j] = min(hi,x[j]+h),max(lo,x[j]-h)
            rp = evaluate(plus) if plus[j] > x[j] else None
            rm = evaluate(minus) if minus[j] < x[j] else None
            if rp is not None and rm is not None:
                col = [(a-b)/(plus[j]-minus[j]) for a,b in zip(rp[1],rm[1])]
            elif rp is not None:
                col = [(a-b)/(plus[j]-x[j]) for a,b in zip(rp[1],residual)]
            elif rm is not None:
                col = [(a-b)/(x[j]-minus[j]) for a,b in zip(residual,rm[1])]
            else:
                col = [0.0]*len(residual)
            cols.append(col)
        gram = [[sum(a*b for a,b in zip(u,v)) for v in cols] for u in cols]
        rhs = [-sum(a*b for a,b in zip(u,residual)) for u in cols]
        # Exclude variables whose local descent direction points outside their bound.
        active = [j for j,(lo,hi) in enumerate(bounds)
                  if (x[j] <= lo+1e-10 and rhs[j] < 0) or (x[j] >= hi-1e-10 and rhs[j] > 0)]
        for j in range(len(x)):
            gram[j][j] += damping*max(gram[j][j],1e-12)
        for j in active:
            for k in range(len(x)):
                gram[j][k] = gram[k][j] = 0.0
            gram[j][j],rhs[j] = 1.0,0.0
        delta = _solve(gram,rhs)
        if delta is None:
            break
        candidate = clip([v+d for v,d in zip(x,delta)])
        trial = evaluate(candidate)
        if trial is not None and trial[0] < sse:
            change = max(abs(a-b) for a,b in zip(x,candidate))
            x,result = candidate,trial
            damping = max(1e-9,damping/3)
            if change < 1e-7 or sse-trial[0] < 1e-13*max(sse,1e-12):
                converged = True
                break
        else:
            if max(abs(v) for v in rhs) < 1e-12:
                converged = True
                break
            damping *= 10
            if damping > 1e12:
                break
    return result[0],x,result[2],converged


def fit_stribeck(points: list[TrajectoryPoint], analysis: dict,
                 calibration: dict) -> StribeckFit:
    """Fit fixed p=2 loss to one forward segment, with provisional quality flags.

    Raises ValueError for inadequate coverage or no feasible moving solution.
    This is a numerical fit, not a certificate of electrical passivity.
    """
    validate_config("analysis",analysis)
    cfg = analysis["stribeck"]
    # Apply the established baseline eligibility requirements first.
    baseline = fit_coulomb_viscous(points,analysis,calibration)
    if len(points) < cfg["min_samples"]:
        raise ValueError("Insufficient Stribeck position samples")
    if baseline.duration_s < cfg["min_duration_s"]:
        raise ValueError("Insufficient Stribeck moving duration")
    if baseline.speed_span_rpm < cfg["min_speed_span_rpm"]:
        raise ValueError("Insufficient Stribeck speed span")
    motion = local_motion(points,analysis)
    # Scale time and velocity to improve numerical conditioning.
    duration = baseline.duration_s
    speed = max(m.omega_rad_s for m in motion)
    times = [(p.time_s-points[0].time_s)/duration for p in points]
    angles = [(p.angle_rad-points[0].angle_rad)/(speed*duration) for p in points]
    speeds = [m.omega_rad_s/speed for m in motion]
    losses = [-m.alpha_rad_s2*duration/speed for m in motion]
    bounds = [(0,cfg["max_coulomb_rad_s2"]*duration/speed),
              (0,cfg["max_excess_rad_s2"]*duration/speed),
              (0,analysis["friction"]["max_viscous_per_s"]*duration),
              (cfg["min_transition_rad_s"]/speed,cfg["max_transition_rad_s"]/speed),
              (min(speeds)/2, max(2.0,2*baseline.initial_omega_rad_s/speed))]
    step = cfg["integration_step_s"]/duration
    def evaluate(x):
        predicted = _integrate(times,x,step)
        if predicted is None:
            return None
        offset = fmean(a-b for a,b in zip(angles,predicted))
        residual = [b+offset-a for a,b in zip(angles,predicted)]
        return sum(r*r for r in residual),residual,offset
    # Include the nested baseline and three transition-speed seeds spanning the observations.
    c0 = baseline.coulomb_rad_s2*duration/speed
    b0 = baseline.viscous_per_s*duration
    v0 = baseline.initial_omega_rad_s/speed
    guesses = [min(speeds)+(max(speeds)-min(speeds))*f for f in (.2,.5,.8)]
    guesses = [min(bounds[3][1],max(bounds[3][0],w)) for w in guesses]
    seeds = [[c0,0,b0,guesses[1],v0]]
    for w in guesses:
        c,d,b = _seed(speeds,losses,w)
        seed = [c,d,b,w,v0]
        seed = [min(hi,max(lo,v)) for v,(lo,hi) in zip(seed,bounds)]
        # A derivative seed can predict premature stopping; reduce losses until feasible.
        for _ in range(12):
            if evaluate(seed) is not None:
                break
            seed[:3] = [v*.8 for v in seed[:3]]
        seeds.append(seed)
    fits = [r for seed in seeds if (r:=_refine(seed,bounds,evaluate,cfg["max_iterations"])) is not None]
    if not fits:
        raise ValueError("No feasible positive-motion Stribeck fit")
    sse,x,offset,converged = min(fits,key=lambda r:r[0])
    c,d,b,w,v = x
    rmse = sqrt(sse/len(points))*speed*duration
    improvement = (1-rmse/baseline.position_rmse_rad if baseline.position_rmse_rad > 1e-12 else 0.0)
    boundary = any(abs(z-lo)<=1e-6*max(1,abs(z)) or abs(z-hi)<=1e-6*max(1,abs(z))
                   for z,(lo,hi) in zip(x,bounds))
    covered = min(speeds) <= .7*w and max(speeds) >= 1.5*w
    flags = []
    if not converged:
        flags.append("numerical convergence not established")
    if boundary:
        flags.append("parameter at numerical boundary")
    if not covered:
        flags.append("transition not bracketed by observed speeds")
    if improvement < cfg["min_relative_rmse_improvement"]:
        flags.append("limited improvement over Coulomb-viscous baseline")
    inertia = baseline.total_inertia_kg_m2
    c,d,b,w,v = c*speed/duration,d*speed/duration,b/duration,w*speed,v*speed
    return StribeckFit(c,d,b,w,2,v,offset*speed*duration+points[0].angle_rad,rmse,
                       baseline.position_rmse_rad,improvement,min(speeds)*speed,speed,
                       len(points),duration,len(fits),converged,boundary,covered,tuple(flags),inertia,
                       None if inertia is None else c*inertia,None if inertia is None else d*inertia,
                       None if inertia is None else (c+d)*inertia,None if inertia is None else b*inertia)
