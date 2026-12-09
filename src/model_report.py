"""Offline model comparison and plot-ready data for a single moving segment."""

from dataclasses import asdict
from math import pi, sqrt, isclose
from statistics import fmean
import csv
from pathlib import Path
from html import escape

from src.friction import fit_coulomb_viscous, _basis
from src.stribeck import fit_stribeck, normalized_loss, _integrate
from src.trajectory import TrajectoryPoint, local_motion


def compare_models(points: list[TrajectoryPoint], analysis: dict, calibration: dict) -> dict:
    """Compare models on identical position samples; keep rejected fits explicit.

    The returned curves span only the local-motion observation range. Torque is
    conditional on inertia and passive coastdown, not a friction certificate.
    """
    report = {"status": "excluded", "reason": None, "preference": None,
              "baseline": None, "stribeck": None, "stribeck_error": None,
              "positions": [], "derivatives": [], "curve": [],
              "uncertainty": "No confidence intervals from a single trajectory; inertia and CPR uncertainty not propagated."}
    try:
        base = fit_coulomb_viscous(points, analysis, calibration)
    except ValueError as exc:
        report["reason"] = str(exc)
        return report
    report["baseline"] = asdict(base)
    report["status"] = "exploratory"
    motion = local_motion(points, analysis)
    lo, hi = min(m.omega_rad_s for m in motion), max(m.omega_rad_s for m in motion)
    times = [p.time_s-points[0].time_s for p in points]
    inertia = base.total_inertia_kg_m2
    baseline_positions = []
    for t in times:
        f, g = _basis(t, base.viscous_per_s)
        baseline_positions.append(base.initial_angle_rad+base.initial_omega_rad_s*f-base.coulomb_rad_s2*g)
    nonlinear_positions = None
    fit = None
    try:
        fit = fit_stribeck(points, analysis, calibration)
        # Reproduce the same scaled integration used by the fitting objective.
        duration, speed = fit.duration_s, fit.observed_max_rad_s
        predicted = _integrate([t/duration for t in times],
                               [fit.coulomb_rad_s2*duration/speed,
                                fit.excess_rad_s2*duration/speed,
                                fit.viscous_per_s*duration,
                                fit.transition_rad_s/speed,
                                fit.initial_omega_rad_s/speed],
                               analysis['stribeck']['integration_step_s']/duration)
        if predicted is None:
            raise ValueError('Nonlinear prediction did not remain in forward motion')
        nonlinear_positions = [fit.initial_angle_rad+a*speed*duration for a in predicted]
        rmse = sqrt(fmean((p.angle_rad-a)**2 for p,a in zip(points,nonlinear_positions)))
        if not isclose(rmse, fit.position_rmse_rad, rel_tol=1e-6, abs_tol=1e-9):
            raise ValueError('Reconstructed nonlinear residuals disagree with fit')
    except ValueError as exc:
        report['stribeck_error'] = str(exc)
        fit, nonlinear_positions = None, None
    if fit is not None:
        report['stribeck'] = asdict(fit)
        report['preference'] = ('stribeck_screening_preferred' if not fit.interpretation_flags
                                else 'nonlinear_not_established')
    else:
        report['preference'] = 'baseline_only_available'
    for i, (p,t,a) in enumerate(zip(points,times,baseline_positions)):
        s = None if nonlinear_positions is None else nonlinear_positions[i]
        report['positions'].append({'time_s':t,'angle_rad':p.angle_rad,
                                    'baseline_rad':a,'stribeck_rad':s,
                                    'baseline_residual_rad':p.angle_rad-a,
                                    'stribeck_residual_rad':None if s is None else p.angle_rad-s})
    def torque(loss):
        return None if inertia is None or loss is None else loss*inertia*1000
    for m in motion:
        loss = -m.alpha_rad_s2
        report['derivatives'].append({'time_s':m.time_s-points[0].time_s,
                                      'speed_rpm':m.omega_rad_s*60/(2*pi),
                                      'loss_rad_s2':loss,'conditional_net_mnm':torque(loss)})
    for i in range(201):
        w = lo+(hi-lo)*i/200
        b = base.coulomb_rad_s2+base.viscous_per_s*w
        s = None if fit is None else normalized_loss(w,fit.coulomb_rad_s2,fit.excess_rad_s2,
                                                     fit.viscous_per_s,fit.transition_rad_s)
        report['curve'].append({'speed_rpm':w*60/(2*pi),'baseline_rad_s2':b,'stribeck_rad_s2':s,
                                'baseline_conditional_mnm':torque(b),'stribeck_conditional_mnm':torque(s)})
    report['observed_speed_rpm'] = [lo*60/(2*pi),hi*60/(2*pi)]
    return report


def write_tables(report: dict, output: Path) -> None:
    """Export plot-ready data; never create an empty or fabricated curve."""
    output.mkdir(parents=True, exist_ok=True)
    for name in ('positions','derivatives','curve'):
        rows = report[name]
        if rows:
            with (output/f'{name}.csv').open('w',newline='') as file:
                writer = csv.DictWriter(file,fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)


def write_svg(report: dict, path: Path, title: str) -> None:
    """Write a dependency-free vector overview; no model extrapolation or CIs."""
    if not report['positions']:
        raise ValueError('No eligible model predictions to plot')
    width,height = 920,1060
    items = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
             '<rect width="100%" height="100%" fill="white"/>',
             '<g font-family="sans-serif" fill="#202a36" font-size="14">',
             f'<text x="70" y="35" font-size="24" font-weight="bold">{escape(title)}</text>',
             '<text x="70" y="60">Exploratory model comparison; not proof of physical friction or electrical passivity.</text>']
    def panel(top,label,xlabel,ylabel,series):
        left,right,bottom=100,880,top+220
        allxy=[(x,y) for _,_,_,xy in series for x,y in xy]
        xmin,xmax=min(x for x,y in allxy),max(x for x,y in allxy)
        ymin,ymax=min(y for x,y in allxy),max(y for x,y in allxy)
        dx=max(xmax-xmin,1e-9); dy=max(ymax-ymin,1e-9)
        ymin-=.06*dy; ymax+=.06*dy
        def sx(x): return left+(x-xmin)/dx*(right-left)
        def sy(y): return bottom-(y-ymin)/(ymax-ymin)*(bottom-top)
        items.append(f'<text x="{left}" y="{top-15}" font-size="17" font-weight="bold">{label}</text>')
        for j in range(6):
            x=xmin+dx*j/5; y=ymin+(ymax-ymin)*j/5
            items.extend([f'<path d="M {sx(x):.2f} {top} V {bottom}" stroke="#e3e6ea"/>',
                          f'<path d="M {left} {sy(y):.2f} H {right}" stroke="#e3e6ea"/>',
                          f'<text x="{sx(x):.2f}" y="{bottom+19}" text-anchor="middle">{x:.3g}</text>',
                          f'<text x="{left-8}" y="{sy(y)+4:.2f}" text-anchor="end">{y:.3g}</text>'])
        items.extend([f'<path d="M {left} {top} V {bottom} H {right}" fill="none" stroke="#354052"/>',
                      f'<text x="490" y="{bottom+40}" text-anchor="middle">{xlabel}</text>',
                      f'<text transform="translate(23 {(top+bottom)/2}) rotate(-90)" text-anchor="middle">{ylabel}</text>'])
        for j,(name,color,dots,xy) in enumerate(series):
            if dots:
                items.extend(f'<circle cx="{sx(x):.2f}" cy="{sy(y):.2f}" r="2" fill="{color}" opacity="0.65"/>' for x,y in xy)
            else:
                coords=' '.join(f'{sx(x):.2f},{sy(y):.2f}' for x,y in xy)
                dash=' stroke-dasharray="6 4"' if name=='Coulomb-viscous' else ''
                items.append(f'<polyline points="{coords}" fill="none" stroke="{color}" stroke-width="2"{dash}/>')
            items.append(f'<text x="{left+220*j}" y="{bottom+60}" fill="{color}">{name}</text>')
    p,d,c=report['positions'],report['derivatives'],report['curve']
    def series(rows,x,fields):
        return [(name,color,dots,[(r[x],r[k]) for r in rows if r[k] is not None]) for k,name,color,dots in fields
                if any(r[k] is not None for r in rows)]
    baseline=('Coulomb-viscous','#a65b12',False); nonlinear=('Stribeck','#135d94',False)
    panel(105,'A. Angular position','Time (s)','Angle (rad)',series(p,'time_s',[
        ('angle_rad','Encoder','#59636c',True),('baseline_rad',*baseline),('stribeck_rad',*nonlinear)]))
    panel(425,'B. Position residuals (measured minus predicted)','Time (s)','Residual (rad)',series(p,'time_s',[
        ('baseline_residual_rad',*baseline),('stribeck_residual_rad',*nonlinear)]))
    panel(745,'C. Normalized retarding loss — observed speed band only','Speed (RPM)','Torque / inertia (rad/s²)',
          series(d,'speed_rpm',[('loss_rad_s2','Local derivatives','#59636c',True)])+
          series(c,'speed_rpm',[('baseline_rad_s2',*baseline),('stribeck_rad_s2',*nonlinear)]))
    items.append('</g></svg>')
    path.write_text('\n'.join(items)+'\n',encoding='utf-8')
