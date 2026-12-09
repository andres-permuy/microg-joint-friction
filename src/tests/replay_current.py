"""Audit historical current at completed speed plateaus; never command hardware."""

import argparse
import csv
from datetime import datetime, timezone
from itertools import groupby
import json
from pathlib import Path
from uuid import uuid4

from src.config_loader import load_config
from src.current_analysis import CurrentObservation, summarize_current
from src.tests.replay_steady_state import replay_file as replay_plateaus


def audit_file(path: Path, hardware: dict, control: dict) -> list[dict]:
    """Reuse the Phase 6 detector and preserve the current time provenance."""
    plateaus = replay_plateaus(path, hardware, control)
    with path.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    groups = [list(g) for key,g in groupby(rows, lambda r: (
        r["phase"], r.get("stage_id", "1"),
        float(r.get("commanded_duty_percent", r.get("duty_percent")))))
        if key[0] == "DRIVE"]
    if len(groups) != len(plateaus):
        raise ValueError("Historical drive grouping differs from Phase 6")
    kt = hardware["motor"]["nominal_torque_constant_nm_per_a"]
    gap = control["steady_state"]["max_gap_s"]
    reports = []
    for plateau, group in zip(plateaus, groups):
        record = {"plateau": plateau, "current": None,
                  "outcome": "excluded", "reason": plateau["metrics"]["reason"]}
        if plateau["outcome"] == "speed_plateau":
            observations = []
            time_sources = set()
            start = plateau["metrics"]["measurement_start_s"]
            end = plateau["metrics"]["measurement_end_s"]
            for row in group:
                flag = row.get("current_fresh", row.get("fresh_safety", "1"))
                if flag not in ("0", "1"):
                    raise ValueError("Malformed historical freshness flag")
                key = next(k for k in ("current_sample_time_s", "safety_sample_time_s", "time_s")
                           if row.get(k))
                t = float(row[key])
                if flag == "1" and start <= t <= end:
                    time_sources.add(key)
                observations.append(CurrentObservation(t, float(row["current_A"]), flag == "1"))
            current = summarize_current(observations, start, end, gap, kt)
            if current["fresh_reads"] != plateau["fresh_current_n"]:
                raise ValueError("Current read count differs from Phase 6")
            record.update(current=current, current_time_fields=sorted(time_sources),
                          freshness_note="Explicit freshness flags where present; duty sweep assumes each row is a new read",
                          outcome="exploratory" if current["coverage_pass"] else "excluded",
                          reason="Uncalibrated signed current only" if current["coverage_pass"] else "Insufficient current coverage")
        reports.append(record)
    return reports


def main() -> None:
    """Write a historical current audit with the exact configuration snapshots."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    args = parser.parse_args()
    hardware, control, calibration = (load_config(n) for n in ("hardware", "control", "calibration"))
    reports = [r for path in args.files for r in audit_file(path, hardware, control)]
    output = Path(__file__).resolve().parents[2]/"results"/(
        f"phase8b_current_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}_{uuid4().hex[:8]}")
    output.mkdir(parents=True)
    manifest = {"method": "Signed arithmetic statistics of unique fresh host current reads in Phase 6 measurement windows",
                "limitations": "No calibrated armature current, independent current samples, friction torque, or historical hardware qualification; nominal Kt proxy is not a physical estimate.",
                "hardware": hardware, "control": control, "calibration": calibration, "intervals": reports}
    (output/"manifest.json").write_text(json.dumps(manifest, indent=2, allow_nan=False)+"\n")
    print(f"Results: {output}")
    for report in reports:
        p = report["plateau"]
        print(f'{p["source_file"]} stage {p["stage_id"]} duty {p["commanded_duty_percent"]}%: {report["outcome"]}')
        c = report["current"]
        if c is not None:
            mean = c["mean_reported_current_a"]
            mean_text = "unavailable" if mean is None else f"{mean:+.6f} A"
            print(f'  {c["fresh_reads"]} fresh reads; mean {mean_text}; max gap {c["max_gap_including_edges_s"]:.4f} s')
            proxy = c["nominal_signed_electromagnetic_torque_proxy_nm"]
            if proxy is not None:
                print(f'  Signed nominal Kt*I proxy: {1000*proxy:+.3f} mNm (not friction torque)')
        else:
            print(f'  {report["reason"]}')
    print("Offline only. No calibrated friction torque inferred.")


if __name__ == "__main__":
    main()
