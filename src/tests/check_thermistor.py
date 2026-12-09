"""Schedule read-only A0 thermistor captures with raw data and run metadata."""

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import statistics
import subprocess
from time import monotonic_ns, sleep
from uuid import uuid4

from src.config_loader import load_config
from src.teensy_interface import TeensyInterface, UINT32_MAX
from src.thermistor import Thermistor

RESULTS = Path(__file__).resolve().parents[2] / "results"


def summarize(readings: list) -> dict:
    """Describe the valid converted readings without implying calibration.

    Args:
        readings: Thermistor measurements from a finite capture.

    Returns:
        Sample count and descriptive statistics for counts, resistance and temperature.
    """
    summary = {"valid_frames": len(readings)}
    # Empty captures must remain distinguishable from zero-valued measurements.
    if readings:
        for field in ("adc_count", "resistance_ohm", "temperature_c"):
            values = [getattr(reading, field) for reading in readings]
            summary[field] = {"mean": statistics.mean(values),
                              "sample_std": statistics.stdev(values) if len(values) > 1 else None,
                              "min": min(values), "max": max(values),
                              "first": values[0], "last": values[-1]}
    return summary


def main() -> int:
    """Acquire scheduled samples and preserve raw data, even on failed runs.

    Returns:
        Zero for a completed capture with no missed slots; otherwise nonzero.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--label", required=True, help="Describe the thermal condition")
    parser.add_argument("--hz", type=float, help="Override configured temperature rate")
    parser.add_argument("--seconds", type=float, help="Override configured test duration")
    parser.add_argument("--reference-c", type=float, help="Optional independent equilibrium reference")
    args = parser.parse_args()
    hardware, calibration, testing = (load_config(name) for name in ("hardware", "calibration", "testing"))
    rate = testing["acquisition"]["temperature_frequency_hz"] if args.hz is None else args.hz
    duration = testing["tests"]["duration_s"] if args.seconds is None else args.seconds
    if not all(math.isfinite(v) and v > 0 for v in (rate, duration)) or rate > 1e9:
        parser.error("Rate and duration must be finite and positive; rate must be <= 1e9 Hz")
    if args.reference_c is not None and (not math.isfinite(args.reference_c) or args.reference_c <= -273.15):
        parser.error("Reference temperature must be finite and above absolute zero")
    period = round(1e9 / rate)
    slots = math.ceil(duration * 1e9 / period)
    display_period = max(1, round(1e9 / testing["acquisition"]["display_frequency_hz"]))
    thermistor = Thermistor(hardware, calibration)

    # Preserve configuration provenance and never overwrite an existing run.
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    directory = RESULTS / f"phase3_thermistor_{stamp}_{uuid4().hex[:8]}"
    directory.mkdir(parents=True, exist_ok=False)
    path = directory / "manifest.json"
    manifest = {"label": args.label, "requested_hz": rate, "requested_duration_s": duration,
                "scheduled_slots": slots, "reference_c": args.reference_c,
                "hardware": hardware, "calibration": calibration, "testing": testing,
                "outcome": "incomplete", "missed_slots": 0, "frames": 0,
                "invalid_thermistor_frames": 0, "invalid_imu_frames": 0,
                "created_utc": datetime.now(timezone.utc).isoformat()}
    for key, cmd in (("git_commit", ["git", "rev-parse", "HEAD"]),
                     ("git_status", ["git", "status", "--short"])):
        try:
            manifest[key] = subprocess.check_output(cmd, cwd=RESULTS.parent, text=True,
                                                    stderr=subprocess.DEVNULL).strip()
        except (OSError, subprocess.CalledProcessError):
            manifest[key] = None
    path.write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Results: {directory}", flush=True)
    readings, request_starts = [], []
    previous_sequence = None
    try:
        with TeensyInterface(hardware) as device, (directory / "frames.jsonl").open("w") as log:
            manifest["protocol"] = device.check_protocol()
            # Schedule against absolute monotonic deadlines and skip expired slots.
            start = monotonic_ns()
            next_display = start
            slot = 0
            while slot < slots:
                deadline = start + slot * period
                remaining = deadline - monotonic_ns()
                if remaining > 0:
                    sleep(remaining / 1e9)
                skipped = min(slots - slot, max(0, (monotonic_ns() - deadline) // period))
                slot += skipped
                manifest["missed_slots"] += skipped
                if slot >= slots:
                    break
                frame = device.read_sample()
                manifest["frames"] += 1
                manifest["invalid_imu_frames"] += int(not frame.imu_valid)
                request_starts.append(frame.host_start_ns)
                record = {**asdict(frame), "scheduled_ns": start + slot * period,
                          "elapsed_s": (frame.host_start_ns - start) / 1e9}

                # Preserve invalid raw counts before failing; no fabricated temperature.
                try:
                    reading = thermistor.convert(frame)
                except ValueError as exc:
                    manifest["invalid_thermistor_frames"] += 1
                    record.update(thermistor=None, conversion_error=str(exc))
                    log.write(json.dumps(record) + "\n")
                    raise
                record["thermistor"] = asdict(reading)
                log.write(json.dumps(record) + "\n")
                readings.append(reading)
                if previous_sequence is not None and frame.sequence != ((previous_sequence + 1) & UINT32_MAX):
                    raise RuntimeError("Unexpected sample sequence discontinuity")
                previous_sequence = frame.sequence

                # Rate-limit terminal output independently of the acquisition schedule.
                now = monotonic_ns()
                if now >= next_display:
                    print(f"{record['elapsed_s']:6.1f} s | A0={reading.adc_count:4d} | "
                          f"R={reading.resistance_ohm:8.1f} ohm | T={reading.temperature_c:6.2f} C (estimate)",
                          flush=True)
                    next_display += ((now - next_display) // display_period + 1) * display_period
                slot += 1
        if not readings:
            raise RuntimeError("No valid thermistor samples acquired")
        manifest["outcome"] = "pass" if manifest["missed_slots"] == 0 else "timing_misses"
    except KeyboardInterrupt:
        manifest.update(outcome="interrupted", error="Operator interrupted")
    except Exception as exc:
        manifest.update(outcome="fail", error=f"{type(exc).__name__}: {exc}")
    finally:
        # Reference comparison is descriptive; never automatically write calibration.
        summary = summarize(readings)
        if len(request_starts) > 1 and request_starts[-1] > request_starts[0]:
            summary["host_poll_hz"] = (len(request_starts) - 1) * 1e9 / (request_starts[-1] - request_starts[0])
        if args.reference_c is not None and readings:
            summary["reference_minus_estimate_c"] = args.reference_c - summary["temperature_c"]["mean"]
        manifest["summary"] = summary
        path.write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps({key: manifest.get(key) for key in ("outcome", "missed_slots", "frames",
          "invalid_thermistor_frames", "invalid_imu_frames", "summary", "error")}, indent=2))
    return 0 if manifest["outcome"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
