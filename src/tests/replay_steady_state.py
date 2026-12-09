"""Replay historical fixed-duty DRIVE segments; no hardware access."""

import argparse
import csv
import hashlib
import json
from dataclasses import asdict
from datetime import datetime, timezone
from itertools import groupby
from pathlib import Path
from statistics import fmean, stdev
from uuid import uuid4

from src.config_loader import load_config
from src.steady_state import PlateauObservation, PlateauState, SteadyStateDetector


def replay_file(path: Path, hardware: dict, control: dict) -> list[dict]:
    """Summarize the first complete speed plateau per contiguous drive interval."""
    with path.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    results = []
    limits = hardware["safety"]
    for (phase, stage, duty), group in groupby(rows, lambda r: (
            r["phase"], r.get("stage_id", "1"),
            float(r.get("commanded_duty_percent", r.get("duty_percent"))))):
        if phase != "DRIVE":
            continue
        segment = list(group)
        detector = SteadyStateDetector(control)  # No independent RPM targets recorded.
        first = float(segment[0]["time_s"])
        accepted = None
        for row in segment:
            t = float(row["time_s"])
            fresh = row.get("fresh_safety", "1") == "1"
            amps = float(row["current_A"])
            # A cached read may retain a known violation; never treat it as fresh PWM.
            valid = (row.get("gap_detected", "0") == "0"
                     and int(row["status"], 0) in (0x02000000, 0x03000000)
                     and limits["min_bus_voltage_v"] <= float(row["voltage_V"]) <= limits["max_bus_voltage_v"]
                     and -limits["regen_current_limit_a"] <= amps <= limits["motor_current_limit_a"])
            result = detector.update(PlateauObservation(t, float(row.get("reported_rpm", row.get("rpm"))),
                        round(duty*32767/100), int(row.get("reported_pwm", row.get("pwm"))) if fresh else None, valid))
            if result.state == PlateauState.COMPLETE:
                accepted = result
                break
        # Select fresh current samples by their own recorded timestamps, not speed-row time.
        current = []
        last_current_t = None
        if accepted:
            for row in segment:
                if row.get("current_fresh", row.get("fresh_safety", "1")) != "1":
                    continue
                current_t = float(row.get("current_sample_time_s") or row.get("safety_sample_time_s") or row["time_s"])
                if (accepted.measurement_start_s <= current_t <= accepted.measurement_end_s
                        and (last_current_t is None or current_t > last_current_t)):
                    current.append(float(row["current_A"]))
                    last_current_t = current_t
        summary = dict(source_file=path.name, source_sha256=digest, stage_id=stage,
                       commanded_duty_percent=duty, drive_rows=len(segment),
                       drive_duration_s=float(segment[-1]["time_s"])-first,
                       target_rpm=None, target_verified=False,
                       outcome="speed_plateau" if accepted else "not_established",
                       metrics=asdict(accepted or result),
                       first_complete_after_s=accepted.measurement_end_s-first if accepted else None,
                       current_kind="uncalibrated controller telemetry; not torque",
                       fresh_current_n=len(current) if accepted else 0,
                       mean_reported_current_a=fmean(current) if accepted and current else None,
                       sd_reported_current_a=stdev(current) if accepted and len(current)>1 else None)
        results.append(summary)
    if not results:
        raise ValueError(f"No DRIVE intervals in {path}")
    return results


def main() -> None:
    """Save reproducible retrospective results with source hashes and thresholds."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", type=Path, nargs="+")
    args = parser.parse_args()
    hardware, control = load_config("hardware"), load_config("control")
    reports = [item for path in args.files for item in replay_file(path, hardware, control)]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output = Path(__file__).resolve().parents[2] / "results" / f"phase6_replay_{stamp}_{uuid4().hex[:8]}"
    output.mkdir(parents=True)
    report = dict(method="fixed-duty speed stability only; no target or physical qualification",
                  time_reference="historical row time, not exact measurement/acknowledgement time",
                  criteria=control["steady_state"], hardware_safety=hardware["safety"], intervals=reports)
    (output / "manifest.json").write_text(json.dumps(report, indent=2)+"\n")
    print(f"Results: {output}")
    for item in reports:
        print(f'{item["source_file"]} stage {item["stage_id"]} duty {item["commanded_duty_percent"]}%: {item["outcome"]}')
        if item["outcome"] == "speed_plateau":
            print(f'  first complete after {item["first_complete_after_s"]:.3f}s; window mean {item["metrics"]["mean_rpm"]:.3f} RPM; fresh current rows {item["fresh_current_n"]}')
        else:
            print(f'  {item["metrics"]["reason"]}')
    print("No motor commands issued. Speed stability is not a torque or safety certificate.")


if __name__ == "__main__":
    main()
