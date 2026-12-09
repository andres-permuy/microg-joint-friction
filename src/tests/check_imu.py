"""Scheduled read-only IMU capture for stationary poses and rate characterization."""

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import subprocess
from time import monotonic_ns, sleep
from uuid import uuid4

from src.config_loader import load_config
from src.imu import Imu, summarize_imu
from src.teensy_interface import TeensyInterface, UINT32_MAX

RESULTS = Path(__file__).resolve().parents[2] / "results"


def main() -> int:
    """Acquire a finite scheduled sample run and save raw data and diagnostics.

    Returns:
        Zero for a valid capture, nonzero for a failed or interrupted capture.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pose", required=True, help="Operator's physical pose label")
    parser.add_argument("--hz", type=float, help="Override configured IMU polling rate")
    parser.add_argument("--seconds", type=float, help="Override configured test duration")
    args = parser.parse_args()
    hardware, calibration, testing = (load_config(name) for name in ("hardware", "calibration", "testing"))
    rate = testing["acquisition"]["imu_frequency_hz"] if args.hz is None else args.hz
    duration = testing["tests"]["duration_s"] if args.seconds is None else args.seconds
    if not all(math.isfinite(v) and v > 0 for v in (rate, duration)) or rate > 1e9:
        parser.error("Rate and duration must be finite and positive; rate must be <= 1e9 Hz")
    period = round(1e9 / rate)
    slots = math.ceil(duration * 1e9 / period)
    imu = Imu(hardware, calibration)
    # Each run gets its own raw data and manifest, including failed captures.
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    directory = RESULTS / f"phase2_imu_{stamp}_{uuid4().hex[:8]}"
    directory.mkdir(parents=True, exist_ok=False)
    manifest = {"pose": args.pose, "requested_hz": rate, "requested_duration_s": duration,
                "scheduled_slots": slots, "hardware": hardware, "calibration": calibration,
                "testing": testing, "outcome": "incomplete", "missed_slots": 0,
                "created_utc": datetime.now(timezone.utc).isoformat()}
    for key, cmd in (("git_commit", ["git", "rev-parse", "HEAD"]),
                     ("git_status", ["git", "status", "--short"])):
        try:
            manifest[key] = subprocess.check_output(cmd, cwd=RESULTS.parent, text=True,
                                                    stderr=subprocess.DEVNULL).strip()
        except (OSError, subprocess.CalledProcessError):
            manifest[key] = None
    path = directory / "manifest.json"
    path.write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Results: {directory}")
    frames = []
    try:
        with TeensyInterface(hardware) as device, (directory / "frames.jsonl").open("w") as log:
            manifest["protocol"] = device.check_protocol()
            # Use absolute deadlines; skip expired slots rather than burst-catching up.
            start = monotonic_ns()
            slot = 0
            while slot < slots:
                deadline = start + slot * period
                remaining = deadline - monotonic_ns()
                if remaining > 0:
                    sleep(remaining / 1e9)
                now = monotonic_ns()
                skipped = min(slots - slot, max(0, (now - deadline) // period))
                slot += skipped
                manifest["missed_slots"] += skipped
                if slot >= slots:
                    break
                frame = device.read_sample()
                frames.append(frame)
                # Log raw values before validation so rejected frames remain auditable.
                log.write(json.dumps({**asdict(frame), "scheduled_ns": start + slot * period}) + "\n")
                if not frame.imu_valid:
                    raise RuntimeError(f"Invalid IMU reading at sequence {frame.sequence}")
                if len(frames) > 1 and frame.sequence != ((frames[-2].sequence + 1) & UINT32_MAX):
                    raise RuntimeError("Unexpected sample sequence discontinuity")
                slot += 1
        if not frames:
            raise RuntimeError("No frames acquired")
        manifest["outcome"] = "pass" if manifest["missed_slots"] == 0 else "timing_misses"
    except KeyboardInterrupt:
        manifest.update(outcome="interrupted", error="Operator interrupted")
    except Exception as exc:
        manifest.update(outcome="fail", error=f"{type(exc).__name__}: {exc}")
    finally:
        # A successful capture is not evidence of calibration or sensor freshness.
        manifest["summary"] = summarize_imu(frames, imu)
        path.write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps({"outcome": manifest["outcome"], "missed_slots": manifest["missed_slots"],
                      "summary": manifest["summary"], "error": manifest.get("error")}, indent=2))
    return 0 if manifest["outcome"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
