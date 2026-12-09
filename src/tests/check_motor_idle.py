"""Capture scheduled, stationary RoboClaw data; no motor commands are implemented."""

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
from src.motor_telemetry import MotorTelemetry
from src.roboclaw_interface import RoboClawInterface

RESULTS = Path(__file__).resolve().parents[2] / "results"


def summarize(frames: list) -> dict:
    """Describe idle telemetry and acquisition timing.

    Args:
        frames: List of accepted raw motor frames.

    Returns:
        Descriptive statistics, distinct from physical calibration.
    """
    summary = {"accepted_frames": len(frames)}
    if not frames:
        return summary
    # Keep electrical signs and register state evidence.
    for name, values in (
        ("m1_current_a", [f.current_ca[0] / 100 for f in frames]),
        ("m2_current_a", [f.current_ca[1] / 100 for f in frames]),
        ("bus_voltage_v", [f.bus_voltage_dv / 10 for f in frames]),
        ("frame_latency_ms", [(f.host_end_ns - f.host_start_ns) / 1e6 for f in frames]),
    ):
        summary[name] = {"mean": statistics.mean(values), "min": min(values), "max": max(values),
                         "sample_std": statistics.stdev(values) if len(values) > 1 else None}
    summary["m1_zero_fraction"] = sum(f.current_ca[0] == 0 for f in frames) / len(frames)
    summary["m1_current_unique_ca"] = sorted({f.current_ca[0] for f in frames})
    summary["encoder_counts_seen"] = sorted({f.encoder_count_raw for f in frames})
    summary["encoder_status_seen"] = sorted({f.encoder_status_raw for f in frames})
    summary["speed_status_seen"] = sorted({f.speed_status_raw for f in frames})
    summary["controller_status_seen"] = sorted({f"0x{f.status_raw:08X}" for f in frames})
    if len(frames) > 1:
        summary["host_poll_hz"] = (len(frames)-1)*1e9 / (frames[-1].host_start_ns-frames[0].host_start_ns)
    return summary


def main() -> int:
    """Acquire scheduled idle frames and retain the results and configuration.

    Returns:
        Zero for a complete accepted capture, nonzero for failure or missed slots.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--label", required=True, help="Describe the stationary condition")
    parser.add_argument("--hz", type=float, help="Override configured motor polling frequency")
    parser.add_argument("--seconds", type=float, help="Override configured duration")
    args = parser.parse_args()
    hardware, calibration, testing = (load_config(name) for name in ("hardware", "calibration", "testing"))
    rate = testing["acquisition"]["motor_frequency_hz"] if args.hz is None else args.hz
    duration = testing["tests"]["duration_s"] if args.seconds is None else args.seconds
    if not all(math.isfinite(v) and v > 0 for v in (rate, duration)) or rate > 1e9:
        parser.error("Rate and duration must be finite and positive; rate <= 1e9 Hz")
    period = round(1e9 / rate)
    slots = math.ceil(duration * 1e9 / period)
    telemetry = MotorTelemetry(hardware, calibration)

    # Create a unique run and retain evidence even if preflight fails.
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    directory = RESULTS / f"phase4_motor_idle_{stamp}_{uuid4().hex[:8]}"
    directory.mkdir(parents=True, exist_ok=False)
    path = directory / "manifest.json"
    manifest = {"label": args.label, "requested_hz": rate, "requested_duration_s": duration,
                "scheduled_slots": slots, "missed_slots": 0, "frames": 0, "outcome": "incomplete",
                "error": None, "hardware": hardware, "calibration": calibration, "testing": testing,
                "created_utc": datetime.now(timezone.utc).isoformat()}
    for key, command in (("git_commit", ["git", "rev-parse", "HEAD"]),
                         ("git_status", ["git", "status", "--short"])):
        try:
            manifest[key] = subprocess.check_output(command, cwd=RESULTS.parent, text=True,
                                                     stderr=subprocess.DEVNULL).strip()
        except (OSError, subprocess.CalledProcessError):
            manifest[key] = None
    path.write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Results: {directory}", flush=True)
    accepted = []
    try:
        with RoboClawInterface(hardware) as device, (directory / "frames.jsonl").open("w") as log:
            manifest["controller_configuration"] = device.read_configuration()
            device.require_configuration(manifest["controller_configuration"])
            # Never retry or clear unexpected flags to force an acceptance pass.
            start = monotonic_ns()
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
                frame = device.read_frame()
                manifest["frames"] += 1
                record = {**asdict(frame), "scheduled_ns": start + slot * period}
                # Preserve rejected raw telemetry with its failure reason.
                try:
                    device.require_idle(frame)
                    value = telemetry.convert(frame, accepted[-1] if accepted else None)
                    if value.encoder_delta_counts not in (None, 0):
                        raise RuntimeError("Encoder count changed during stationary capture")
                    record["motor"] = asdict(value)
                except Exception as exc:
                    record.update(accepted=False, error=str(exc))
                    log.write(json.dumps(record) + "\n")
                    raise
                record["accepted"] = True
                log.write(json.dumps(record) + "\n")
                accepted.append(frame)
                slot += 1
        if not accepted:
            raise RuntimeError("No accepted frames")
        manifest["outcome"] = "pass" if manifest["missed_slots"] == 0 else "timing_misses"
    except KeyboardInterrupt:
        manifest.update(outcome="interrupted", error="Operator interrupted")
    except Exception as exc:
        manifest.update(outcome="fail", error=f"{type(exc).__name__}: {exc}")
    finally:
        manifest["summary"] = summarize(accepted)
        path.write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps({key: manifest[key] for key in ("outcome", "missed_slots", "frames", "summary", "error")}, indent=2))
    return 0 if manifest["outcome"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
