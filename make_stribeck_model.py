#!/usr/bin/env python3
"""Fit the moving loss law to archived forward coasts, offline, one fit per latch."""
import argparse
import csv
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sys
import tempfile

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    from scipy.integrate import cumulative_trapezoid
    from scipy.optimize import lsq_linear, minimize_scalar
except ImportError as exc:
    raise SystemExit(f"{exc}. Use .venv/bin/python and install requirements-analysis.txt first.")

ROOT = Path(__file__).resolve().parent
ANGLES = (0, 30, 60, 90)
RPM = 30 / np.pi
BLUE = "#075868"
ORANGE = "#a04d20"


def read_json(path):
    return json.loads(path.read_text())


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def columns(path, *names):
    with path.open(newline="") as stream:
        data = np.array([[float(row[name]) for name in names] for row in csv.DictReader(stream)])
    if not data.size or not np.isfinite(data).all():
        raise ValueError(f"Empty or nonfinite table: {path}")
    return data.T


@dataclass
class Coast:
    name: str
    time: np.ndarray
    omega: np.ndarray
    loss: np.ndarray
    position: np.ndarray

    def __post_init__(self):
        # Profile out the initial angle and speed separately for each release.
        trend = np.column_stack((np.ones(len(self.time)), self.time - self.time[0]))
        self.trend, _ = np.linalg.qr(trend)
        self.target = self.detrend(-self.position)
        self.linear = self.design(np.column_stack((np.ones(len(self.time)), self.omega)))

    def detrend(self, values):
        return (values - self.trend @ (self.trend.T @ values)) / np.sqrt(len(self.time))

    def design(self, values):
        velocity = cumulative_trapezoid(values, self.time, axis=0, initial=0)
        angle = cumulative_trapezoid(velocity, self.time, axis=0, initial=0)
        return self.detrend(angle)


def read_coasts(data_dir, mode, selected):
    groups = {angle: [] for angle in ANGLES}
    inventory = []
    seen = set()
    signature = None
    settings = None
    matched = set()
    assembly_signature = None
    for bundle in sorted(data_dir.glob("pass_*")):
        if not bundle.is_dir():
            continue
        manifest_hash = digest(bundle / "manifest.json")
        if selected is not None and manifest_hash not in selected:
            continue
        matched.add(manifest_hash)
        hashes = read_json(bundle / "checksums.json")
        for name in hashes:
            if Path(name).name != name or digest(bundle / name) != hashes[name]:
                raise ValueError(f"Checksum mismatch: {bundle}/{name}")
        record = read_json(bundle / "manifest.json")
        window = read_json(bundle / "window.json")
        model = read_json(bundle / "model.json")
        required = {"manifest.json", "window.json", "model.json"}
        if not required <= hashes.keys() or model["source_sha256"]["manifest.json"] != manifest_hash:
            raise ValueError(f"Incomplete provenance: {bundle}")
        if mode != record["mode"] or mode != model["mode"]:
            raise ValueError(f"Environment mismatch: {bundle}")
        row = dict(bundle=bundle.name, slot=record["slot"], primary=record["primary"],
                   angle_deg=record["operator_orientation_deg"], manifest_sha256=manifest_hash,
                   combined_sha256=hashes.get("combined.csv"), status="excluded")
        inventory.append(row)
        if record.get("experiment_kind") == "encoder-onset-v1":
            row["experiment_kind"] = "encoder-onset-v1"
            if (record["outcome"] != "complete" or record["fault_latched"] or not record["final_idle_verified"]
                    or not window["usable_window"]):
                row["reason"] = window.get("reason",record["reason"])
                continue
            raw_hash = row["combined_sha256"]
            if (not raw_hash or raw_hash != model["source_sha256"].get("combined.csv")
                    or model.get("onset") != window or window["status"] not in ("detected","no_confirmed_onset_at_cap")
                    or (row["slot"],row["primary"],row["angle_deg"]) != (model["slot"],model["primary"],model["angle_deg"])
                    or record["orientation_screen"]["matched_nominal_angle_deg"] != row["angle_deg"]):
                raise ValueError(f"Inconsistent onset bundle: {bundle}")
            protocol = window["protocol"]
            steps = protocol.get("steps_percent")
            if steps is None and protocol.get("step_percent") == .25:
                steps = [.25*i for i in range(1,13)]
            if not steps or any(b <= a for a,b in zip([0]+steps,steps)):
                raise ValueError(f"Missing or invalid recorded ramp steps: {bundle}")
            schedule = ", ".join(f"{v:g}" for v in steps)
            row["ramp_schedule_percent"] = schedule
            if window["event"]:
                first_command = int(window["event"]["first"]["command_raw"])
                commands = [round(v*32767/100) for v in steps]
                if first_command not in commands:
                    raise ValueError(f"Onset sample command is outside its recorded schedule: {bundle}")
                index = commands.index(first_command)
                row["prior_command_percent"] = steps[index-1] if index else 0.
                row["onset_command_percent"] = steps[index]
                confirmed = window["event"]["confirmed"]
                row["confirmation_pwm_percent"] = 100 * confirmed["reported_pwm"] / 32767
                row["confirmation_delay_s"] = confirmed["encoder_time_s"] - window["event"]["first"]["encoder_time_s"]
            if raw_hash in seen:
                row["reason"] = "Duplicate combined recording"
                continue
            seen.add(raw_hash)
            row.update(status="included", onset=window)
        if row.get("experiment_kind") == "encoder-onset-v1" or window.get("usable_window"):
            assembly = (record["source_configs"],record["nominal_cpr"],record["research_plan"]["supply_description"],
                        record["phase_window"]["max_specific_force_g"])
            if assembly_signature is not None and assembly_signature != assembly:
                raise ValueError("Different hardware, calibration, supply or phase settings. Select a matched --series.")
            assembly_signature = assembly
        if row.get("experiment_kind") == "encoder-onset-v1":
            if settings is None:
                settings = record["source_configs"]["analysis"], None
            continue
        if (record["outcome"] != "complete" or record["fault_latched"] is not False
                or record["final_idle_verified"] is not True or not window["usable_window"]
                or not model["baseline"]):
            row["reason"] = model.get("reason") or window.get("reason") or record["reason"]
            continue
        required.update(("combined.csv", "derivatives.csv", "positions.csv"))
        raw_hash = hashes.get("combined.csv")
        angle = row["angle_deg"]
        if (not required <= hashes.keys() or raw_hash != model["source_sha256"]["combined.csv"]
                or raw_hash != window["combined_sha256"] or manifest_hash != window["manifest_sha256"]
                or (row["slot"],row["primary"]) != (model["slot"],model["primary"])
                or record["orientation_screen"]["matched_nominal_angle_deg"] != angle
                or angle != model["angle_deg"] or angle not in groups):
            raise ValueError(f"Inconsistent eligible bundle: {bundle}")
        # The saved plan embeds the approval text for each slot in its envelope.
        plan = dict(record["research_plan"])
        plan["envelope"] = {k: v for k, v in plan["envelope"].items()
                            if k not in ("qualified_by", "qualification_reference")}
        inertia = model["baseline"]["total_inertia_kg_m2"]
        comparison = [record["source_configs"], plan, record["nominal_cpr"], inertia,
                      record["phase_window"]["max_specific_force_g"], model["method"]]
        if signature is not None and comparison != signature:
            raise ValueError(f"Different acquisition, calibration or analysis settings at {bundle}. "
                             "Select a matched --series.")
        signature = comparison
        settings = record["source_configs"]["analysis"], inertia
        if raw_hash in seen:
            row["reason"] = "Duplicate combined recording"
            continue
        seen.add(raw_hash)
        t, rpm, loss = columns(bundle / "derivatives.csv", "time_s", "speed_rpm", "loss_rad_s2")
        pt, pos = columns(bundle / "positions.csv", "time_s", "angle_rad")
        if (len(t) < 4 or np.any(np.diff(t) <= 0) or np.any(np.diff(pt) <= 0)
                or np.any(rpm <= 0) or len(pt) != window["eligible_samples"]
                or np.max(np.diff(t)) > settings[0]["trajectory"]["max_gap_s"]):
            raise ValueError(f"Unexpected eligible trajectory in {bundle}")
        index = np.searchsorted(pt, t)
        if np.any(index >= len(pt)) or not np.array_equal(pt[index], t):
            raise ValueError(f"Derivative and position timestamps differ in {bundle}")
        groups[angle].append(Coast(bundle.name, t, rpm / RPM, loss, pos[index]))
        row.update(status="included", points=len(t), median_surface_c=window["median_surface_c"],
                   positions_sha256=hashes["positions.csv"], derivatives_sha256=hashes["derivatives.csv"])
    if selected is not None and selected - matched:
        raise ValueError("Some selected captures have no published bundle. Replay those passes first.")
    if not seen:
        raise ValueError(f"No eligible {mode} passes in {data_dir}")
    return groups, inventory, settings


def fit_models(coasts, analysis):
    """Position integral of c + b*w + d*exp(-(w/ws)^2), conditional on encoder speed."""
    cfg = analysis["stribeck"]
    target = np.concatenate([c.target for c in coasts])
    linear = np.vstack([c.linear for c in coasts])
    limits = [cfg["max_coulomb_rad_s2"], analysis["friction"]["max_viscous_per_s"]]

    def solve(ws):
        design = linear
        upper = limits
        if ws is not None:
            extra = np.concatenate([c.design(np.exp(-(c.omega / ws)**2)) for c in coasts])
            design = np.column_stack((linear, extra))
            upper = [*limits, cfg["max_excess_rad_s2"]]
        fit = lsq_linear(design, target, bounds=(0, upper), method="bvls")
        if not fit.success:
            raise ValueError(f"Position fit failed: {fit.message}")
        return dict(c=float(fit.x[0]), b=float(fit.x[1]), excess=float(fit.x[2]) if ws else 0.,
                    ws=ws, position_rmse_rad=float(np.sqrt(2 * fit.cost / len(coasts))))

    base = solve(None)
    grid = np.geomspace(cfg["min_transition_rad_s"], cfg["max_transition_rad_s"], 61)
    candidates = [solve(float(w)) for w in grid]
    errors = [item["position_rmse_rad"] for item in candidates]
    index = int(np.argmin(errors))
    if 0 < index < len(grid) - 1:
        search = minimize_scalar(lambda w: solve(w)["position_rmse_rad"],
                                 bounds=(grid[index-1], grid[index+1]), method="bounded")
        if search.success:
            candidates.append(solve(float(search.x)))
    best = min(candidates, key=lambda item: item["position_rmse_rad"])
    return base, best


def predict(fit, rpm):
    omega = rpm / RPM
    baseline = fit["c"] + fit["b"] * omega
    if fit["ws"] is None:
        return baseline
    return baseline + fit["excess"] * np.exp(-(omega / fit["ws"])**2)


def binned_observations(coast, edges):
    speed = coast.omega * RPM
    result = []
    for index, (low, high) in enumerate(zip(edges[:-1], edges[1:])):
        inside = (low <= speed) & ((speed < high) if index < len(edges)-2 else (speed <= high))
        result.append([float(np.median(a[inside])) for a in (speed, coast.loss)]
                      if np.any(inside) else [np.nan, np.nan])
    return np.array(result)


def summarize(coasts, analysis):
    low = max(min(c.omega) for c in coasts) * RPM
    high = min(max(c.omega) for c in coasts) * RPM
    if low >= high:
        raise ValueError("No common measured speed band for these repeats")
    edges = np.linspace(low, high, 21)
    samples = np.array([binned_observations(c, edges) for c in coasts])
    # Every displayed bin and prediction score has an observation from every repeat.
    bins = samples[:, np.isfinite(samples).all(axis=(0, 2)), :]
    if not bins.shape[1]:
        raise ValueError("No commonly occupied speed bins")
    baseline, nonlinear = fit_models(coasts, analysis)
    folds = []
    if len(coasts) > 1:
        for i, held in enumerate(coasts):
            train = coasts[:i] + coasts[i+1:]
            observed_rpm, loss = bins[i].T
            errors = [float(np.sqrt(np.mean((predict(f, observed_rpm) - loss)**2)))
                      for f in fit_models(train, analysis)]
            folds.append(dict(bundle=held.name, baseline_rmse_rad_s2=errors[0], stribeck_rmse_rad_s2=errors[1]))
    average_errors = {model: float(np.mean([fold[model+"_rmse_rad_s2"] for fold in folds]))
                      for model in ("baseline","stribeck")} if folds else None
    flags = []
    if not low <= .7 * nonlinear["ws"] * RPM <= 1.5 * nonlinear["ws"] * RPM <= high:
        flags.append("Common speed band does not bracket the fitted transition.")
    bounds = analysis["stribeck"]
    for key, upper in (("c",bounds["max_coulomb_rad_s2"]), ("excess",bounds["max_excess_rad_s2"]),
                       ("b",analysis["friction"]["max_viscous_per_s"])):
        if np.isclose(nonlinear[key],0) or np.isclose(nonlinear[key],upper):
            flags.append(f"{key} is on a numerical bound.")
    if np.isclose(nonlinear["ws"],bounds["min_transition_rad_s"]) or np.isclose(nonlinear["ws"],bounds["max_transition_rad_s"]):
        flags.append("Transition speed is on a numerical bound.")
    return dict(n=len(coasts), domain_rpm=[float(low), float(high)], baseline=baseline, stribeck=nonlinear,
                occupied_bins=bins.shape[1], folds=folds, mean_held_out_rmse_rad_s2=average_errors,
                interpretation_flags=flags), bins


def theory(ax):
    speed = np.linspace(.012, 1, 300)
    loss = .47 + .48 * np.exp(-(speed/.19)**2) + .46 * speed
    for sign in (-1, 1):
        ax.plot(sign*speed, sign*loss, color="#4c5864", lw=1.8)
    ax.axvline(0, color="#a5aeb5", lw=.8)
    ax.axhline(0, color="#a5aeb5", lw=.8)
    ax.hlines(.47, 0, .92, color=ORANGE, ls=":", lw=1.2)
    ax.annotate("Coulomb level", (.83,.47), (.24,.13), fontsize=8,
                arrowprops=dict(arrowstyle="-", color=ORANGE, lw=.7))
    ax.annotate("Low-speed drop", (.12,.83), (-1.08,1.20), fontsize=8,
                arrowprops=dict(arrowstyle="-", lw=.7))
    ax.annotate("Viscous rise", (.84,.86), (.26,1.36), fontsize=8,
                arrowprops=dict(arrowstyle="-", lw=.7))
    ax.set(xlim=(-1.12,1.12), ylim=(-1.18,1.58), xlabel="Signed speed", ylabel="Signed loss",
           xticks=[], yticks=[])
    ax.set_title("Idealized friction law", loc="left", fontsize=13, fontweight="bold")


def render(report, observations, path):
    plt.rcParams.update({"font.family":"DejaVu Sans", "svg.fonttype":"none", "svg.hashsalt":"stribeck-pool-1",
                         "axes.spines.top":False, "axes.spines.right":False, "axes.labelcolor":"#33414a",
                         "text.color":"#182b35", "xtick.color":"#45545e", "ytick.color":"#45545e"})
    onset_rows = [r for r in report["inventory"] if r.get("experiment_kind") == "encoder-onset-v1"
                  and r["status"] == "included"]
    fig = plt.figure(figsize=(13.4, 10.6 if onset_rows else 8.2))
    grid = fig.add_gridspec(2, 3, width_ratios=(1,1,.79), left=.08, right=.975, top=.80,
                            bottom=.36 if onset_rows else .15, wspace=.30, hspace=.47)
    mode = {"ground":"Ground rehearsal", "reduced-g":"Reduced gravity"}[report["mode"]]
    count = sum(g["n"] for g in report["orientations"].values())
    fig.text(.08,.936,"Stribeck model", fontsize=25, fontweight="bold")
    fig.text(.08,.884,f"{mode}  /  {count} forward releases  /  pooled by fixture orientation",fontsize=12)
    inertia = report["inertia_kg_m2"]
    scale = 1000 * inertia if inertia is not None else 1
    ylabel = "Conditional net torque (mN·m)" if inertia is not None else "Net loss / inertia (rad/s²)"
    first = None
    for index, angle in enumerate(ANGLES):
        ax = fig.add_subplot(grid[index//2, index%2], sharex=first, sharey=first)
        if first is None:
            first = ax
        data = report["orientations"].get(angle)
        if data:
            bins = observations[angle]
            x = np.mean(bins[:,:,0],axis=0)
            y = bins[:,:,1]*scale
            avg = np.mean(y, axis=0)
            ax.vlines(x, np.min(y,axis=0), np.max(y,axis=0), color="#98a7af", lw=.9)
            ax.scatter(x, avg, s=18, facecolor="white", edgecolor="#6c7983", lw=.9, zorder=3)
            rpm = np.linspace(*data["domain_rpm"], 240)
            ax.plot(rpm, predict(data["stribeck"], rpm)*scale, color=BLUE, lw=2.6)
            ax.plot(rpm, predict(data["baseline"], rpm)*scale, color=ORANGE, lw=1.5, ls=(0,(4,3)))
            ax.set_title(f"{angle}°    ·    {data['n']} releases", loc="left", fontsize=12, fontweight="bold")
        else:
            ax.set_title(f"{angle}°    ·    No eligible release", loc="left", fontsize=12)
        if index//2:
            ax.set_xlabel("Forward shaft speed (RPM)")
        if index%2 == 0:
            ax.set_ylabel(ylabel)
        ax.grid(axis="y", color="#e2e7ea", lw=.7)
        ax.set_axisbelow(True)
    first.set_xlim(left=0)
    first.set_ylim(bottom=min(0, first.get_ylim()[0]))
    theory(fig.add_subplot(grid[0,2]))
    notes = fig.add_subplot(grid[1,2])
    notes.axis("off")
    notes.set_xlim(0,1)
    notes.set_ylim(0,1)
    notes.text(0,1.00,"Reading the measurements",fontsize=13,fontweight="bold")
    notes.plot([0,.15],[.84,.84],color=BLUE,lw=2.6)
    notes.text(.20,.84,"Pooled Stribeck fit",va="center",fontsize=10)
    notes.plot([0,.15],[.70,.70],color=ORANGE,lw=1.5,ls=(0,(4,3)))
    notes.text(.20,.70,"Coulomb + viscous fit",va="center",fontsize=10)
    notes.plot([.075,.075],[.50,.62],color="#98a7af",lw=1)
    notes.plot(.075,.56,"o",markeredgecolor="#6c7983",markerfacecolor="white",ms=5)
    notes.text(.20,.56,"Encoder loss by speed bin",va="center",fontsize=10)
    notes.text(0,.40,"Dots average the release medians.\nWhiskers span those medians.",va="top",fontsize=9,linespacing=1.5)
    notes.text(0,.16,"The signed reference is schematic.\nReverse motion and static breakaway\nwere unmeasured.",va="top",fontsize=9,linespacing=1.5)
    if onset_rows:
        ax = fig.add_axes([.08,.15,.55,.115])
        ax.set_title("Forward motion onset by fixture angle",loc="left",fontsize=12,fontweight="bold")
        # Offset repeated markers horizontally so individual runs remain visible.
        for angle in ANGLES:
            group = [r for r in onset_rows if r["angle_deg"] == angle]
            for i,row in enumerate(group):
                entry = row["onset"]
                event = entry["event"]
                x = angle + (i-(len(group)-1)/2)*min(2,10/len(group))
                level = event["applied_pwm_percent"] if event else entry["peak_applied_pwm_percent"]
                is_pilot = "step_percent" in entry["protocol"]
                if event:
                    confirmed = row["confirmation_pwm_percent"]
                    ax.vlines(x,level,confirmed,color=ORANGE if is_pilot else BLUE,lw=1.5)
                    ax.plot(x,confirmed,marker="_",ms=9,color=ORANGE if is_pilot else BLUE)
                ax.scatter(x,level,marker=("s" if is_pilot else "o") if event else "^",
                           facecolor="white" if is_pilot else BLUE, edgecolor=ORANGE if is_pilot else BLUE,s=32)
        ax.set(xlim=(-10,100),ylim=(0,1.15*max(r["onset"]["peak_applied_pwm_percent"] for r in onset_rows)+.015),xticks=list(ANGLES),xlabel="Fixture angle (°)",ylabel="Applied PWM (%)")
        ax.grid(axis="y",alpha=.22)
        fig.text(.68,.235,"Circle   Fine ramp, detected onset\nSquare   Coarse pilot, detected onset\nTriangle   No confirmed onset at cap",
                 va="top",fontsize=9,linespacing=1.6)
        fig.text(.68,.179,"Bar ends at the PWM sampled at confirmation.\nAn overlapping bar indicates the same PWM.",
                 va="top",fontsize=9)
    caption = (f"Torque uses provisional total inertia J = {inertia:.7g} kg·m²." if inertia is not None
               else "The recorded calibration supplies no total inertia.")
    fig.text(.08,.065,caption+"   Curves cover the shared measured speed band at each latch.",fontsize=10)
    compared = [g for g in report["orientations"].values() if g["folds"]]
    if compared:
        better = [str(a)+"°" for a,g in report["orientations"].items() if g["folds"]
                  and g["mean_held_out_rmse_rad_s2"]["stribeck"] < g["mean_held_out_rmse_rad_s2"]["baseline"]]
        fig.text(.08,.032,"Lower mean held-out error for the Stribeck fit: "+(", ".join(better) if better else "none of the repeated orientations")+".",fontsize=10)
    fig.savefig(path,format="svg",metadata={"Date":None})
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["ground","reduced-g"], help="Required when both environments exist")
    parser.add_argument("--results", type=Path, default=ROOT / "model_results", help="Root of the per-pass bundles")
    parser.add_argument("--series", type=Path, help="Include only captures in this recordings series, including nested attempts")
    parser.add_argument("--output-dir", type=Path, help="Directory for the summary SVG and JSON")
    args = parser.parse_args()
    modes = [m for m in ("ground","reduced-g") if any((args.results/m).glob("pass_*"))]
    mode = args.mode or (modes[0] if len(modes) == 1 else None)
    if mode is None:
        parser.error("Choose --mode ground or --mode reduced-g for the desired collection.")
    selected = ({digest(f) for f in args.series.rglob("manifest.json")
                 if f.is_file() and f.parent.name == "capture" and f.parent.parent.parent.name == mode}
                if args.series else None)
    groups, inventory, (analysis, inertia) = read_coasts(args.results/mode, mode, selected)
    report = dict(mode=mode, inertia_kg_m2=inertia, method="pooled-position-integral-v1",
                  law="loss = c + b*w + excess*exp(-(w/ws)^2), w in rad/s",
                  units={"c":"rad/s²","b":"1/s","excess":"rad/s²","ws":"rad/s"},
                  inventory=inventory, orientations={})
    onset_rows = [r for r in inventory if r.get("experiment_kind") == "encoder-onset-v1"]
    if onset_rows:
        report["breakaway"] = dict(method="encoder-onset-v1", quantity="applied PWM at first persistent encoder motion",
                                   unit="percent", breakaway_torque_mNm=None,
                                   included=sum(r["status"] == "included" for r in onset_rows))
    observations = {}
    for angle, releases in groups.items():
        if releases:
            summary, bins = summarize(releases, analysis)
            report["orientations"][angle] = summary
            observations[angle] = bins
    output = args.output_dir or args.results / mode
    if selected is not None and args.output_dir is None:
        key = hashlib.sha256("".join(sorted(selected)).encode()).hexdigest()[:12]
        output = output / f"series_{key}"
    output.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output) as scratch:
        staged = Path(scratch)
        render(report, observations, staged/"Stribeck_Model.svg")
        (staged/"Stribeck_Model.json").write_text(json.dumps(report,indent=2,allow_nan=False)+"\n")
        for name in ("Stribeck_Model.json","Stribeck_Model.svg"):
            (staged/name).replace(output/name)
    print(f"{output/'Stribeck_Model.svg'}")
    print(f"{output/'Stribeck_Model.json'}")
    for row in inventory:
        if row["status"] == "excluded":
            print(f"Excluded {row['bundle']}: {row['reason']}")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError) as exc:
        sys.exit(str(exc))
