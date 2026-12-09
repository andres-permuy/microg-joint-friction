"""Reconstruct exploratory encoder trajectories from legacy coastdown CSV files."""

import argparse
import csv
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
from itertools import groupby
import json
from math import pi
from pathlib import Path
from uuid import uuid4

from src.coastdown import ReleaseSample, assess_release
from src.config_loader import load_config, validate_config
from src.trajectory import EncoderObservation, reconstruct, local_motion


def replay_file(path: Path, hardware: dict, control: dict, analysis: dict, *, position_segments: list | None = None) -> tuple[list[dict], list[dict]]:
    """Retain all audit outcomes; derive moving curves only for complete indicators.

    Legacy records use nominal 2000 CPR. They cannot verify electrical passivity.
    A velocity floor trims the end of the candidate before derivative estimation.
    """
    cpr = control["rpm_targeting"]["historical_cpr"]
    cfg = analysis["trajectory"]
    with path.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    reports, curves = [], []
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    for (stage, active), group in groupby(rows, lambda row: (
            row.get("stage_id", "1"), row["phase"] in ("RELEASE", "COAST"))):
        if not active:
            continue
        segment = list(group)
        samples = [ReleaseSample(
            float(row["time_s"]), int(row.get("encoder_count", row.get("encoder"))),
            float(row.get("reported_rpm", row.get("rpm"))),
            int(row.get("reported_pwm", row.get("pwm"))), float(row["current_A"]),
            float(row["voltage_V"]), int(row["status"], 0),
            row.get("fresh_safety", "1") == "1" and
            row.get("current_fresh", row.get("fresh_safety", "1")) == "1",
            row.get("gap_detected", "0") == "1") for row in segment]
        audit = assess_release(samples, hardware, control)
        report = {"source_file": path.name, "source_sha256": digest, "stage_id": stage,
                  "first_release_row_s": samples[0].time_s, "audit": audit,
                  "counts_per_revolution": cpr, "cpr_calibrated": False,
                  "passive_coast_verified": False, "orientation_deg": None,
                  "fit_points": 0, "analysis_outcome": "excluded"}
        reports.append(report)
        if audit["outcome"] != "indicators_complete" or segment[0]["phase"] != "RELEASE":
            report["analysis_reason"] = "Incomplete or rejected release audit"
            continue
        # Start only after candidate confirmation; trim before terminal rest and low-speed ambiguity.
        moving = []
        for sample in samples:
            rel = sample.time_s-samples[0].time_s
            if rel < audit["coast_candidate_s"]:
                continue
            if rel >= audit["standstill_observed_s"] or sample.speed_rpm < cfg["min_rpm"]:
                break
            moving.append(EncoderObservation(sample.time_s, sample.encoder_count, sample.gap_detected))
        report["moving_rows"] = len(moving)
        if not moving:
            report["analysis_reason"] = "No moving observations above the provisional floor"
            continue
        points = reconstruct(moving,cpr,cfg["max_gap_s"])
        if position_segments is not None:
            position_segments.append((report, points))
        estimates = local_motion(points,analysis)
        retained = [e for e in estimates if e.omega_rad_s*60/(2*pi) >= cfg["min_rpm"]]
        report.update(fit_points=len(retained), segment_count=points[-1].segment+1,
                      analysis_outcome="exploratory" if retained else "excluded",
                      analysis_reason="Not electrically qualified" if retained else "Insufficient derivative window support")
        if retained:
            rpm = [e.omega_rad_s*60/(2*pi) for e in retained]
            loss = [-e.alpha_rad_s2 for e in retained]
            report.update(min_rpm=min(rpm),max_rpm=max(rpm), min_negative_alpha_rad_s2=min(loss),
                          max_negative_alpha_rad_s2=max(loss), positive_acceleration_points=sum(x<0 for x in loss))
        # Preserve signed derivative estimates, including below-floor results, with eligibility flags.
        for e in estimates:
            rpm = e.omega_rad_s*60/(2*pi)
            curves.append({"source_file":path.name,"stage_id":stage,
                           "time_since_candidate_s":e.time_s-moving[0].time_s,
                           **asdict(e),"rpm":rpm,"negative_alpha_rad_s2":-e.alpha_rad_s2,
                           "above_speed_floor":rpm>=cfg["min_rpm"],
                           "passive_coast_verified":False})
    if not reports:
        raise ValueError(f"No release intervals in {path}")
    return reports, curves


def main() -> None:
    """Export provenance, audit results and provisional derivative points."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files",nargs="+",type=Path)
    parser.add_argument("--window-s",type=float,help="Override analysis window for sensitivity checks")
    args = parser.parse_args()
    hardware,control,analysis = (load_config(name) for name in ("hardware","control","analysis"))
    if args.window_s is not None:
        analysis["trajectory"]["window_s"] = args.window_s
    validate_config("analysis",analysis)
    reports,curves = [],[]
    for path in args.files:
        a,b = replay_file(path,hardware,control,analysis)
        reports.extend(a)
        curves.extend(b)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output = Path(__file__).resolve().parents[2]/"results"/f"phase8a_trajectory_{stamp}_{uuid4().hex[:8]}"
    output.mkdir(parents=True)
    (output/"manifest.json").write_text(json.dumps({"method":"local angle quadratics; legacy row time; exploratory only",
        "analysis":analysis,"hardware":hardware,"audit_dwell_settings":control["simulation"],
        "intervals":reports},indent=2,allow_nan=False)+"\n")
    if curves:
        with (output/"trajectory.csv").open("w",newline="",encoding="utf-8") as stream:
            writer = csv.DictWriter(stream,fieldnames=list(curves[0]))
            writer.writeheader()
            writer.writerows(curves)
    print(f"Results: {output}")
    for row in reports:
        print(f'{row["source_file"]} stage {row["stage_id"]}: {row["analysis_outcome"]} | {row["fit_points"]} points')
        if row["fit_points"]:
            print(f'  speed: {row["min_rpm"]:.3f}–{row["max_rpm"]:.3f} RPM; -alpha: '
                  f'{row["min_negative_alpha_rad_s2"]:.3f}–{row["max_negative_alpha_rad_s2"]:.3f} rad/s²')
    print("Exploratory only. No torque, fitted friction parameters or physical passivity claimed.")


if __name__ == "__main__":
    main()
