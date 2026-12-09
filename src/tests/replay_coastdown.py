"""Audit legacy CSV release intervals without opening hardware or changing data."""

import argparse
import csv
import hashlib
import json
from datetime import datetime, timezone
from itertools import groupby
from pathlib import Path
from uuid import uuid4

from src.coastdown import ReleaseSample, assess_release
from src.config_loader import load_config


def replay_file(path: Path, hardware: dict, control: dict) -> list[dict]:
    """Adapt legacy duty-check and V5/V6.1/V8 rows to release observations.

    Args:
        path: Original CSV recording.
        hardware: Current baseline used for retrospective guard checks.
        control: Existing simulation dwell criteria used for the audit.

    Returns:
        One summary per contiguous release/coast interval.
    """
    with path.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    summaries = []
    # Group by stage and contiguous post-release phase; never join separate trials.
    for (stage, active), group in groupby(rows, lambda row: (
            row.get("stage_id", "1"), row["phase"] in ("RELEASE", "COAST"))):
        if not active:
            continue
        segment = list(group)
        samples = []
        for row in segment:
            # Duty-check samples are full telemetry reads; other versions flag cached reads.
            fresh = row.get("fresh_safety", "1") == "1"
            fresh = fresh and row.get("current_fresh", row.get("fresh_safety", "1")) == "1"
            samples.append(ReleaseSample(
                float(row["time_s"]), int(row.get("encoder_count", row.get("encoder"))),
                float(row.get("reported_rpm", row.get("rpm"))),
                int(row.get("reported_pwm", row.get("pwm"))), float(row["current_A"]),
                float(row["voltage_V"]), int(row["status"], 0), fresh,
                row.get("gap_detected", "0") == "1"))
        summary = assess_release(samples, hardware, control)
        # These row times are not the exact zero-command or measurement timestamps.
        summary.update(stage_id=stage, source_file=path.name,
                       source_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                       first_release_row_s=samples[0].time_s,
                       recorded_coast_rows=sum(row["phase"] == "COAST" for row in segment),
                       starts_with_release=segment[0]["phase"] == "RELEASE")
        if not summary["starts_with_release"]:
            summary.update(outcome="rejected", reason="Recording lacks release start")
        summaries.append(summary)
    if not summaries:
        raise ValueError(f"No release/coast intervals in {path}")
    return summaries


def main() -> None:
    """Read named files, print an evidence summary and preserve its provenance."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    args = parser.parse_args()
    hardware, control = load_config("hardware"), load_config("control")
    reports = []
    for path in args.files:
        reports.extend(replay_file(path, hardware, control))
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    root = Path(__file__).resolve().parents[2]
    output = root / "results" / f"phase5c_replay_{stamp}_{uuid4().hex[:8]}"
    output.mkdir(parents=True)
    report = {"method": "retrospective indicators only; not physical qualification",
              "time_reference": "first recorded release row, not command acknowledgement",
              "hardware": hardware, "audit_dwell_settings": control["simulation"],
              "intervals": reports}
    (output / "manifest.json").write_text(json.dumps(report, indent=2)+"\n")
    print(f"Results: {output}")
    for item in reports:
        print(f'{item["source_file"]} stage {item["stage_id"]}: {item["outcome"]}')
        print("  zero PWM / candidate / standstill confirmed (s):",
              *(round(item[k], 3) if item[k] is not None else None for k in
                ("first_zero_pwm_s", "coast_candidate_s", "standstill_confirmed_s")))
        print("  candidate RPM:", item["coast_candidate_rpm"], "|", item["reason"])
    print("No motor commands issued. Passive coast and physical safety are unverified.")


if __name__ == "__main__":
    main()
