"""Explicit live read-only diagnostic; excluded from unittest discovery."""

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import statistics
import subprocess
from time import monotonic_ns
from uuid import uuid4

from src.config_loader import load_config
from src.roboclaw_interface import RoboClawInterface
from src.teensy_interface import TeensyInterface, UINT32_MAX

RESULTS = Path(__file__).resolve().parents[2] / "results"


def main() -> int:
    """Benchmark one device, record raw frames and save the test outcome.

    Returns:
        Zero on successful diagnostics; nonzero on failure or interruption.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("device", choices=("roboclaw", "teensy"))
    parser.add_argument("--frames", type=int, help="Override testing.yaml frame count")
    args = parser.parse_args()
    hardware = load_config("hardware")
    testing = load_config("testing")
    count = testing["tests"]["benchmark_frames"] if args.frames is None else args.frames
    if count <= 0:
        parser.error("--frames must be positive")

    # Keep separate run directories so earlier raw data cannot be overwritten.
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    directory = RESULTS / f"phase1_{args.device}_{stamp}_{uuid4().hex[:8]}"
    directory.mkdir(parents=True, exist_ok=False)
    manifest = {"device": args.device, "requested_frames": count,
                "hardware": hardware, "testing": testing,
                "calibration": load_config("calibration"), "outcome": "incomplete",
                "created_utc": datetime.now(timezone.utc).isoformat()}
    # Capture code provenance without requiring a clean development checkout.
    for key, command in (("git_commit", ["git", "rev-parse", "HEAD"]),
                         ("git_status", ["git", "status", "--short"])):
        try:
            manifest[key] = subprocess.check_output(command, cwd=RESULTS.parent,
                                                    text=True, stderr=subprocess.DEVNULL).strip()
        except (OSError, subprocess.CalledProcessError):
            manifest[key] = None
    path = directory / "manifest.json"
    path.write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Results: {directory}")
    durations = []
    previous = None
    first = None
    last = None
    completed = 0
    start = None
    end = None
    interface = RoboClawInterface(hardware) if args.device == "roboclaw" else TeensyInterface(hardware)
    try:
        with interface as device, (directory / "frames.jsonl").open("w", encoding="utf-8") as log:
            # Check configuration or protocol before acquiring diagnostic frames.
            if args.device == "roboclaw":
                manifest["readback"] = device.read_configuration()
                print(json.dumps(manifest["readback"], indent=2))
                device.require_configuration(manifest["readback"])
            else:
                print(f"Teensy port: {device.port}")
                manifest["protocol"] = device.check_protocol()
                print(manifest["protocol"])
            start = monotonic_ns()
            for _ in range(count):
                frame = device.read_frame() if args.device == "roboclaw" else device.read_sample()
                # Save raw data before applying acceptance checks, including bad frames.
                record = asdict(frame)
                log.write(json.dumps(record) + "\n")
                if args.device == "roboclaw":
                    device.require_idle(frame)
                else:
                    if not frame.imu_valid:
                        raise RuntimeError(f"Invalid IMU read at sequence {frame.sequence}")
                    if previous is not None and frame.sequence != ((previous + 1) & UINT32_MAX):
                        raise RuntimeError(f"Sequence discontinuity: {previous} -> {frame.sequence}")
                    previous = frame.sequence
                durations.append((frame.host_end_ns - frame.host_start_ns) / 1e6)
                completed += 1
                if first is None:
                    first = record
                last = record
            end = monotonic_ns()
        manifest["outcome"] = "pass"
    except KeyboardInterrupt:
        manifest.update(outcome="interrupted", error="Operator interrupted")
    except Exception as exc:
        manifest.update(outcome="fail", error=f"{type(exc).__name__}: {exc}")
    finally:
        # Save timing statistics even when a run stops prematurely.
        manifest["completed_frames"] = completed
        if start is not None and durations:
            elapsed = ((end or monotonic_ns()) - start) / 1e9
            ordered = sorted(durations)
            manifest["timing"] = {
                "elapsed_s": elapsed, "effective_frames_per_s": completed / elapsed,
                "mean_frame_ms": statistics.mean(durations),
                "p99_frame_ms": ordered[math.ceil(0.99 * len(ordered)) - 1],
                "max_frame_ms": max(durations),
            }
        path.write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Completed {completed}/{count} frames")
    if first is not None:
        print("First frame:", json.dumps(first))
        print("Last frame:", json.dumps(last))
        print("Timing:", json.dumps(manifest["timing"], indent=2))
    if manifest["outcome"] == "pass":
        print("PASS: read-only interface diagnostic; not calibration or sample freshness.")
        return 0
    print(f"{manifest['outcome'].upper()}: {manifest.get('error', 'Unknown failure')}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
