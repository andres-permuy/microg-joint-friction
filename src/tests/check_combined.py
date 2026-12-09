"""Benchmark stationary combined acquisition; no motor actuation is implemented."""

import argparse
import csv
from contextlib import contextmanager
import gc
from datetime import datetime, timezone
import json
import math
import resource
from pathlib import Path
import statistics
import subprocess
from time import monotonic_ns
from uuid import uuid4

from src.acquisition import CombinedAcquisition, run_scheduled
from src.config_loader import load_config
from src.imu import Imu
from src.roboclaw_interface import RoboClawInterface
from src.teensy_interface import TeensyInterface

RESULTS = Path(__file__).resolve().parents[2] / "results"


def flatten(record: dict, prefix: str = "") -> dict:
    """Flatten nested raw and converted fields into CSV columns."""
    output = {}
    for key, value in record.items():
        name = prefix + key
        if isinstance(value, dict):
            output.update(flatten(value, name + "."))
        elif isinstance(value, (tuple, list)):
            for index, item in enumerate(value):
                output[name + "." + str(index)] = item
        else:
            output[name] = value
    return output


def write_csv(records: list[dict], path: Path) -> None:
    """Write a derived CSV without delaying the acquisition loop."""
    rows = [flatten(record) for record in records]
    fields = list(dict.fromkeys(key for row in rows for key in row))
    if rows:
        with path.open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)


def read_recorded_frames(path: Path) -> list[dict]:
    """Load persisted frames after capture; reject malformed records explicitly."""
    records = []
    with path.open(encoding="utf-8") as handle:
        for number, line in enumerate(handle, 1):
            try:
                record = json.loads(line)
                if not isinstance(record, dict) or type(record.get("accepted")) is not bool:
                    raise ValueError("Expected a frame with boolean acceptance")
            except ValueError as exc:
                raise ValueError(f"Invalid JSONL frame at line {number}: {exc}") from exc
            records.append(record)
    return records


def summarize(records: list[dict], imu: Imu, period_ns: int) -> dict:
    """Describe timing, electrical measurements and stationary sensor estimates."""
    accepted = [r for r in records if r["accepted"]]
    result = {"accepted_frames": len(accepted), "rejected_frames": len(records) - len(accepted)}
    if not accepted:
        return result

    def stats(values: list) -> dict:
        ordered = sorted(values)
        return {"mean": statistics.mean(values), "min": min(values), "max": max(values),
                "p99": ordered[math.ceil(.99 * len(ordered)) - 1],
                "sample_std": statistics.stdev(values) if len(values) > 1 else None}

    result["capture_latency_ms"] = stats([(r["host_end_ns"] - r["host_start_ns"]) / 1e6 for r in accepted])
    result["start_lateness_ms"] = stats([(r["host_start_ns"] - r["scheduled_ns"]) / 1e6 for r in accepted])
    result["deadline_overruns"] = sum(r["host_end_ns"] > r["scheduled_ns"] + period_ns for r in accepted)
    result["host_midpoint_skew_ms"] = stats([r["timing"]["host_midpoint_skew_ms"] for r in accepted])
    if len(accepted) > 1:
        starts = [r["host_start_ns"] for r in accepted]
        result["effective_hz"] = (len(starts) - 1) * 1e9 / (starts[-1] - starts[0])
        result["host_interval_ms"] = stats([(b - a) / 1e6 for a, b in zip(starts, starts[1:])])
        result["device_interval_ms"] = stats([r["timing"]["device_delta_us"] / 1000 for r in accepted[1:]])
        result["identical_adjacent_imu_raw_fraction"] = statistics.mean(r["timing"]["identical_adjacent_imu_raw"] for r in accepted[1:])
    result["bus_voltage_v"] = stats([r["motor"]["bus_voltage_v"] for r in accepted])
    result["m1_reported_current_a"] = stats([r["motor"]["current_a"][0] for r in accepted])
    result["temperature_c_estimate"] = stats([r["thermistor"]["temperature_c"] for r in accepted])
    for key in ("accel_g", "gyro_deg_s"):
        result[key] = [stats(list(axis)) for axis in zip(*(r["imu"][key] for r in accepted))]
    result["accel_norm_g"] = stats([math.hypot(*r["imu"]["accel_g"]) for r in accepted])
    try:
        result["fixture_orientation"] = imu.estimate_fixture_orientation(tuple(axis["mean"] for axis in result["accel_g"]))
    except ValueError as exc:
        result["fixture_orientation"] = {"error": str(exc)}
    result["orientation_note"] = "Assumes operator-held stationary fixture; prior reference, not absolute shaft calibration"
    return result


@contextmanager
def trace_gc(mode: str, evidence: dict):
    """Record cyclic collection timing, restoring the original GC state on exit.

    The paused mode is only for this bounded stationary diagnostic. It does not
    disable reference counting or change any hardware behavior.
    """
    if mode not in ("normal", "paused"):
        raise ValueError("GC mode must be normal or paused")
    enabled = gc.isenabled()
    events = []
    starts = {}

    def callback(phase: str, info: dict) -> None:
        now = monotonic_ns()
        generation = info["generation"]
        if phase == "start":
            starts[generation] = now
        elif phase == "stop" and generation in starts:
            events.append({"generation": generation, "start_ns": starts.pop(generation),
                           "end_ns": now, "collected": info["collected"],
                           "uncollectable": info["uncollectable"]})

    evidence.update(mode=mode, originally_enabled=enabled, thresholds=list(gc.get_threshold()),
                    peak_rss_before_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                    events=events)
    if mode == "paused":
        gc.disable()
    gc.callbacks.append(callback)
    try:
        evidence["enabled_during_capture"] = gc.isenabled()
        yield
    finally:
        gc.callbacks.remove(callback)
        if enabled:
            gc.enable()
        else:
            gc.disable()
        evidence["enabled_after_capture"] = gc.isenabled()
        evidence["peak_rss_after_kib"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss


def summarize_gc(evidence: dict, records: list[dict], period_ns: int) -> dict:
    """Associate long collections with overlapping capture windows, not causation."""
    events = evidence.get("events", [])
    long_events = []
    for event in events:
        duration_ms = (event["end_ns"] - event["start_ns"]) / 1e6
        if duration_ms < 1.0:
            continue
        slots = [r["slot"] for r in records
                 if r["host_start_ns"] < event["end_ns"] and r["host_end_ns"] > event["start_ns"]]
        overrun_slots = [r["slot"] for r in records if r["slot"] in slots and
                         r["host_end_ns"] > r["scheduled_ns"] + period_ns]
        long_events.append({**event, "duration_ms": duration_ms, "overlapping_capture_slots": slots,
                            "overlapping_overrun_slots": overrun_slots})
    return {"mode": evidence.get("mode"), "collection_count": len(events),
            "collections_by_generation": {str(i): sum(e["generation"] == i for e in events)
                                          for i in range(3)},
            "max_collection_ms": max(((e["end_ns"] - e["start_ns"]) / 1e6 for e in events), default=0.0),
            "long_events": long_events,
            "peak_rss_before_kib": evidence.get("peak_rss_before_kib"),
            "peak_rss_after_kib": evidence.get("peak_rss_after_kib")}


def main() -> int:
    """Capture stationary frames and persist raw JSONL, derived CSV and manifest."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--label", required=True, help="Describe stationary fixture and thermistor placement")
    parser.add_argument("--hz", type=float)
    parser.add_argument("--seconds", type=float)
    parser.add_argument("--gc-mode", choices=("normal", "paused"), default="normal",
                        help="Trace normal GC or temporarily pause automatic cyclic collection")
    args = parser.parse_args()
    configs = {name: load_config(name) for name in ("hardware", "calibration", "testing", "control")}
    hardware, calibration, testing = (configs[name] for name in ("hardware", "calibration", "testing"))
    rate = min(testing["acquisition"]["motor_frequency_hz"], testing["acquisition"]["imu_frequency_hz"]) if args.hz is None else args.hz
    duration = testing["tests"]["duration_s"] if args.seconds is None else args.seconds
    if not (math.isfinite(rate) and 0 < rate <= 100 and math.isfinite(duration) and 0 < duration <= 120):
        parser.error("Rate must be in (0,100] Hz and duration in (0,120] s")
    period = round(1e9 / rate)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    directory = RESULTS / f"phase7_combined_{stamp}_{uuid4().hex[:8]}"
    directory.mkdir(parents=True, exist_ok=False)
    manifest_path = directory / "manifest.json"
    manifest = {"label": args.label, "created_utc": datetime.now(timezone.utc).isoformat(),
                "requested_hz": rate, "requested_duration_s": duration, "outcome": "incomplete",
                "error": None, "configs": configs,
                "method": "stationary sequential polling; host timing proxies, not simultaneous or freshness proof"}
    for key, command in (("git_commit", ["git", "rev-parse", "HEAD"]), ("git_status", ["git", "status", "--short"])):
        try:
            manifest[key] = subprocess.check_output(command, cwd=RESULTS.parent, text=True, stderr=subprocess.DEVNULL).strip()
        except (OSError, subprocess.CalledProcessError):
            manifest[key] = None
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Results: {directory}", flush=True)
    raw_path = directory / "frames.jsonl"
    manifest["recording_strategy"] = "stream_jsonl_then_reload"
    manifest["gc_diagnostic"] = {}
    try:
        with RoboClawInterface(hardware) as motor, TeensyInterface(hardware) as teensy, raw_path.open("w", encoding="utf-8") as log:
            manifest["controller_configuration"] = motor.read_configuration()
            motor.require_configuration(manifest["controller_configuration"])
            manifest["teensy_protocol"] = teensy.check_protocol()
            manifest["teensy_port"] = teensy.port
            acquisition = CombinedAcquisition(hardware, calibration, motor, teensy)

            def persist(record: dict) -> None:
                # Write raw evidence before accepting a frame. CSV is derived after capture.
                log.write(json.dumps(record, allow_nan=False) + "\n")

            with trace_gc(args.gc_mode, manifest["gc_diagnostic"]):
                manifest["schedule"] = run_scheduled(acquisition.capture, persist, rate, duration)
        schedule = manifest["schedule"]
        if schedule["failed"]:
            manifest.update(outcome="fail", error="Rejected acquisition frame; see raw record")
        elif schedule["missed_slots"] or not schedule["acquired"]:
            manifest["outcome"] = "timing_misses"
        else:
            manifest["outcome"] = "pass"
    except KeyboardInterrupt:
        manifest.update(outcome="interrupted", error="Operator interrupted")
    except Exception as exc:
        manifest.update(outcome="fail", error=f"{type(exc).__name__}: {exc}")
    finally:
        manifest["frames"] = None
        try:
            # The file is closed and GC state restored before rebuilding the records.
            records = read_recorded_frames(raw_path) if raw_path.exists() else []
            manifest["frames"] = len(records)
            schedule = manifest.get("schedule")
            if schedule is not None and len(records) != schedule["acquired"]:
                raise ValueError("Persisted frame count differs from scheduler count")
            if schedule is not None and schedule["failed"] and records:
                manifest["error"] = str(records[-1]["errors"])
            manifest["gc_summary"] = summarize_gc(manifest["gc_diagnostic"], records, period)
            manifest["summary"] = summarize(records, Imu(hardware, calibration), period)
            write_csv(records, directory / "frames.csv")
        except Exception as exc:
            manifest.update(outcome="fail", export_error=f"{type(exc).__name__}: {exc}")
        manifest_path.write_text(json.dumps(manifest, indent=2, allow_nan=False) + "\n")
    print(json.dumps({key: manifest.get(key) for key in ("outcome", "frames", "schedule", "summary", "gc_summary", "error", "export_error")}, indent=2))
    print("No motor commands issued. Host polling does not establish sensor freshness or physical safety.")
    return 0 if manifest["outcome"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
