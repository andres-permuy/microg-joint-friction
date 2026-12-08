
#!/usr/bin/env python3

import argparse
import csv
import math
import time

from pathlib import Path
from datetime import datetime
from basicmicro import Basicmicro


# ==================================================
# CONFIGURATION
# ==================================================

PORT = "/dev/serial/by-id/usb-Basicmicro_Inc._USB_Roboclaw_2x7A-if00"
ADDRESS = 128
BAUD = 38400

SAMPLE_INTERVAL = 0.01
DISPLAY_INTERVAL = 0.5
REFRESH_INTERVAL = 0.1
SAFETY_INTERVAL = 0.05

MAX_CURRENT = 1.77
MAX_REGEN = 0.99

# Updated hardware readbacks -- December 8, 2026
EXPECTED_CURRENT_LIMITS = (177, 199)
EXPECTED_VOLTAGE_LIMITS = (212, 242, 0)

MIN_VOLTAGE = 21.7
MAX_VOLTAGE = 24.5

RELEASE_TIMEOUT = 1.0
COAST_TIMEOUT = 10.0

IDLE_MASK = 0x03000000
M1_IDLE = 0x01000000


# ==================================================
# COMMAND LINE ARGUMENTS
# ==================================================

parser = argparse.ArgumentParser()

parser.add_argument("--duty", type=float, default=10.0)
parser.add_argument("--duration", type=float, default=30.0)
parser.add_argument("--cpr", type=int, default=2000)
parser.add_argument("--max-speed", type=int, default=133333)

parser.add_argument("--run", action="store_true")

parser.add_argument(
    "--bench-qualified",
    action="store_true",
    help="Confirm lab-approved current protection, independent stop, "
         "safe release and guarded bench setup have been verified"
)

parser.add_argument(
    "--extended-qualified",
    action="store_true",
    help="Confirm the requested duty, duration and speed envelope "
         "have been qualified by staged testing"
)

args = parser.parse_args()

if not 0 < args.duty <= 10:
    parser.error("Duty must be between 0 and 10 percent")

if not 0 < args.duration <= 30:
    parser.error("Duration must be between 0 and 30 seconds")

if args.cpr <= 0 or args.max_speed <= 0:
    parser.error("CPR and speed limit must be positive")

if args.run and not args.bench_qualified:
    parser.error("Powered operation requires --bench-qualified")

if args.run and (args.duty > 2 or args.duration > 0.5):
    if not args.extended_qualified:
        parser.error("Extended operating conditions require qualification")

DUTY_RAW = round(args.duty / 100 * 32767)


# ==================================================
# ROBOCLAW CONNECTION
# ==================================================

r = Basicmicro(PORT, BAUD)

if not r.Open():
    raise RuntimeError("Could not connect to RoboClaw")

print("Connected to RoboClaw")


def read(method):
    result = method(ADDRESS)

    if not result or not result[0]:
        raise RuntimeError(f"{method.__name__} failed")

    return result[1:]


def signed32(value):
    return ((int(value) + 2**31) % 2**32) - 2**31


def command_duty(duty):
    if not r.DutyM1(ADDRESS, duty):
        raise RuntimeError(f"Duty command failed: {duty}")


def read_safety():
    return {
        "pwm": read(r.ReadPWMs)[0],
        "current": read(r.ReadCurrents)[0] / 100,
        "voltage": read(r.ReadMainBatteryVoltage)[0] / 10,
        "status": read(r.ReadError)[0]
    }


def check_safety(data):

    if data["status"] & ~IDLE_MASK:
        raise RuntimeError(
            f"Controller fault: "
            f"0x{data['status']:08X} | "
            f"Telemetry: {data}"
        )

    if data["current"] >= MAX_CURRENT:
        raise RuntimeError(
            f"Drive current threshold reached | "
            f"Telemetry: {data}"
        )

    if data["current"] <= -MAX_REGEN:
        raise RuntimeError(
            f"Negative current threshold reached | "
            f"Telemetry: {data}"
        )

    if not MIN_VOLTAGE <= data["voltage"] <= MAX_VOLTAGE:
        raise RuntimeError(
            f"Bus voltage outside limits | "
            f"Telemetry: {data}"
        )


# ==================================================
# PREFLIGHT
# ==================================================

firmware = read(r.ReadVersion)
limits = read(r.ReadM1MaxCurrent)
idle = read(r.GetPWMIdle)
timeout = read(r.GetTimeout)
voltage_limits = read(r.ReadMinMaxMainVoltages)
encoder_modes = read(r.ReadEncoderModes)
pin_functions = read(r.ReadPinFunctions)

safety = read_safety()

initial_speed = signed32(read(r.ReadSpeedM1)[0])

print("Firmware:", firmware)
print("Current limits:", limits)
print("Idle configuration:", idle)
print("Communication timeout:", timeout)
print("Voltage limits:", voltage_limits)
print("Encoder modes:", encoder_modes)
print("Pin functions:", pin_functions)
print("Initial telemetry:", safety)
print("Initial speed:", initial_speed)

issues = []

for name, actual, expected in [
    ("current limits", tuple(limits), EXPECTED_CURRENT_LIMITS),
    ("M1 idle configuration", tuple(idle[:2]), (0.0, False)),
    ("communication timeout", tuple(timeout), (1.0,)),
    ("voltage limits", tuple(voltage_limits), EXPECTED_VOLTAGE_LIMITS),
    ("encoder modes", tuple(encoder_modes), (0, 0)),
    ("pin functions", tuple(pin_functions), (0, 0, 20, 0, 0)),
    ("idle status", safety["status"], IDLE_MASK),
    ("initial PWM", safety["pwm"], 0),
    ("initial speed", initial_speed, 0),
]:
    if actual != expected:
        issues.append(
            f"{name}: actual={actual!r}, expected={expected!r}"
        )

if limits[0] == 0:
    issues.append(
        "M1 maximum current readback is zero; "
        "do not assume protection is active"
    )

if abs(safety["current"]) > 0.05:
    issues.append("Unexpected initial current")

try:
    check_safety(safety)
except RuntimeError as exc:
    issues.append(str(exc))

if issues:
    print("\nPREFLIGHT FAILED — no motor commands sent")

    for issue in issues:
        print(" -", issue)

    raise SystemExit(1)

print("\nPREFLIGHT PASSED")
print(f"Duty: {args.duty}%")
print(f"Raw duty: {DUTY_RAW}")
print(f"Powered duration: {args.duration}s")
print(f"Encoder CPR: {args.cpr}")
print(f"Speed ceiling: {args.max_speed} counts/s")
print(f"Sampling interval: {SAMPLE_INTERVAL}s")
print(f"Display interval: {DISPLAY_INTERVAL}s")

if not args.run:
    print("\nPreflight only. Motor not energized.")
    raise SystemExit(0)


# ==================================================
# CSV CONFIGURATION
# ==================================================

Path("data").mkdir(exist_ok=True)

filename = Path("data") / (
    "motor_velocity_"
    + datetime.now().strftime("%Y%m%d_%H%M%S")
    + ".csv"
)

sample_count = 0
drive_samples = 0
missed_intervals = 0

previous_encoder = None
previous_time = None

phase = "DRIVE"

release_start = None
coast_start = None
stationary_since = None

motion_attempted = False
completed = False

start = time.monotonic()


# ==================================================
# EXPERIMENT
# ==================================================

with open(filename, "x", newline="") as f:

    writer = csv.writer(f)

    writer.writerow([
        "sample",
        "time_s",
        "phase",
        "actual_dt_s",
        "encoder_count",
        "delta_count",
        "calculated_counts_s",
        "calculated_rad_s",
        "calculated_rpm",
        "reported_counts_s",
        "reported_rpm",
        "rpm_difference",
        "speed_sample_time_s",
        "commanded_duty_percent",
        "reported_pwm",
        "current_A",
        "voltage_V",
        "status",
        "safety_sample_time_s"
    ])

    try:

        print("\nSTARTING POWERED EXPERIMENT")
        print(f"Data file: {filename}\n", flush=True)

        motion_attempted = True
        start = time.monotonic()

        command_duty(DUTY_RAW)

        next_sample = start
        next_display = start
        next_refresh = start + REFRESH_INTERVAL
        next_safety = start

        safety_time = start

        while True:

            now = time.monotonic()

            # --------------------------------------
            # MOTOR COMMAND AND PHASE TRANSITIONS
            # --------------------------------------

            if phase == "DRIVE":

                if now - start >= args.duration:

                    phase = "RELEASE"
                    release_start = time.monotonic()

                    print(
                        "\nRequesting zero duty",
                        flush=True
                    )

                    command_duty(0)

                elif now >= next_refresh:

                    command_duty(DUTY_RAW)
                    next_refresh = now + REFRESH_INTERVAL

            elif phase == "RELEASE":

                if now - release_start > RELEASE_TIMEOUT:
                    raise RuntimeError(
                        "Release timeout: idle not verified"
                    )

            elif phase == "COAST":

                if now - coast_start > COAST_TIMEOUT:
                    raise RuntimeError(
                        "Motor did not stop within coast timeout"
                    )

            # --------------------------------------
            # SAMPLE TIMING
            # --------------------------------------

            delay = next_sample - time.monotonic()

            if delay > 0:
                time.sleep(delay)

            # --------------------------------------
            # ENCODER POSITION
            # --------------------------------------

            t_before = time.monotonic()

            encoder = signed32(read(r.ReadEncM1)[0])

            t_after = time.monotonic()

            sample_time = (t_before + t_after) / 2

            # --------------------------------------
            # ROBOCLAW VELOCITY
            # --------------------------------------

            speed_before = time.monotonic()

            reported_speed = signed32(
                read(r.ReadSpeedM1)[0]
            )

            speed_after = time.monotonic()

            speed_sample_time = (
                speed_before + speed_after
            ) / 2

            reported_rpm = reported_speed * 60 / args.cpr

            # --------------------------------------
            # ELECTRICAL TELEMETRY
            # --------------------------------------

            fresh_safety = (
                time.monotonic() >= next_safety
                or phase == "RELEASE"
            )

            if fresh_safety:

                safety = read_safety()
                safety_time = time.monotonic()

                next_safety = safety_time + SAFETY_INTERVAL

            # --------------------------------------
            # NUMERICAL DIFFERENTIATION
            # --------------------------------------

            elapsed = sample_time - start

            actual_dt = None
            delta_count = None

            calculated_speed = None
            calculated_rad_s = None
            calculated_rpm = None
            rpm_difference = None

            if previous_encoder is not None:

                actual_dt = sample_time - previous_time

                delta_count = signed32(
                    encoder - previous_encoder
                )

                calculated_speed = delta_count / actual_dt

                calculated_rad_s = (
                    calculated_speed * 2 * math.pi / args.cpr
                )

                calculated_rpm = (
                    calculated_speed * 60 / args.cpr
                )

                rpm_difference = calculated_rpm - reported_rpm

            commanded_duty = (
                args.duty if phase == "DRIVE" else 0
            )

            # --------------------------------------
            # LOG BEFORE CHECKING FOR FAULTS
            # --------------------------------------

            writer.writerow([
                sample_count,
                elapsed,
                phase,
                actual_dt,
                encoder,
                delta_count,
                calculated_speed,
                calculated_rad_s,
                calculated_rpm,
                reported_speed,
                reported_rpm,
                rpm_difference,
                speed_sample_time - start,
                commanded_duty,
                safety["pwm"],
                safety["current"],
                safety["voltage"],
                f"0x{safety['status']:08X}",
                safety_time - start
            ])

            sample_count += 1

            if phase == "DRIVE":
                drive_samples += 1

            # --------------------------------------
            # SAFETY CHECKS
            # --------------------------------------

            try:

                check_safety(safety)

                if abs(reported_speed) > args.max_speed:
                    raise RuntimeError(
                        f"Speed ceiling exceeded: "
                        f"{reported_speed} counts/s"
                    )

            except RuntimeError:

                f.flush()

                print("\nFAULT TELEMETRY", flush=True)

                print("Time:", elapsed)
                print("Phase:", phase)
                print("Encoder:", encoder)
                print("Speed:", reported_speed)
                print("PWM:", safety["pwm"])
                print("Current:", safety["current"])
                print("Voltage:", safety["voltage"])

                print(
                    f"Status: 0x{safety['status']:08X}",
                    flush=True
                )

                raise

            # --------------------------------------
            # RELEASE VERIFICATION
            # --------------------------------------

            if phase == "RELEASE" and fresh_safety:

                if (
                    safety["pwm"] == 0
                    and safety["status"] & M1_IDLE
                ):

                    phase = "COAST"
                    coast_start = time.monotonic()

                    print(
                        "\nZero PWM and M1 idle verified",
                        flush=True
                    )

            elif phase == "COAST" and fresh_safety:

                if safety["pwm"] != 0:
                    raise RuntimeError(
                        "PWM became active during coast"
                    )

                if not safety["status"] & M1_IDLE:
                    raise RuntimeError(
                        "M1 idle status lost"
                    )

            # --------------------------------------
            # TERMINAL OUTPUT EVERY 0.5 SECONDS
            # --------------------------------------

            if sample_time >= next_display:

                calc_text = (
                    f"{calculated_rpm:8.2f}"
                    if calculated_rpm is not None
                    else "     N/A"
                )

                dt_text = (
                    f"{actual_dt * 1000:.2f}"
                    if actual_dt is not None
                    else "N/A"
                )

                print(
                    f"{elapsed:6.2f}s | "
                    f"{phase:7s} | "
                    f"Enc={encoder:10d} | "
                    f"Calc={calc_text} RPM | "
                    f"Read={reported_rpm:8.2f} RPM | "
                    f"PWM={safety['pwm']:5d} | "
                    f"I={safety['current']:+.2f} A | "
                    f"V={safety['voltage']:.1f} V | "
                    f"dt={dt_text} ms",
                    flush=True
                )

                while next_display <= sample_time:
                    next_display += DISPLAY_INTERVAL

                f.flush()

            # --------------------------------------
            # STATIONARY MOTOR VERIFICATION
            # --------------------------------------

            if phase == "COAST":

                stationary = (
                    reported_speed == 0
                    and delta_count == 0
                    and safety["pwm"] == 0
                    and abs(safety["current"]) <= 0.05
                    and safety["status"] == IDLE_MASK
                )

                if stationary:

                    if stationary_since is None:
                        stationary_since = sample_time

                    elif sample_time - stationary_since >= 0.5:

                        completed = True

                        print("\nMotor stationary.")

                        break

                else:
                    stationary_since = None

            previous_encoder = encoder
            previous_time = sample_time

            # --------------------------------------
            # MISSED SAMPLING DEADLINES
            # --------------------------------------

            next_sample += SAMPLE_INTERVAL

            now = time.monotonic()

            if next_sample < now:

                missed = math.floor(
                    (now - next_sample) / SAMPLE_INTERVAL
                ) + 1

                missed_intervals += missed

                next_sample += missed * SAMPLE_INTERVAL

    except KeyboardInterrupt:

        print("\nEXPERIMENT INTERRUPTED")

    except Exception as exc:

        print(
            f"\nEXPERIMENT ABORTED: {exc}",
            flush=True
        )

    finally:

        # ------------------------------------------
        # FINAL STOP COMMAND
        # ------------------------------------------

        if motion_attempted:

            final_verified = False

            try:

                print("\nSending final zero-duty command")

                command_duty(0)

                deadline = time.monotonic() + RELEASE_TIMEOUT

                while time.monotonic() < deadline:

                    final = read_safety()

                    final_speed = signed32(
                        read(r.ReadSpeedM1)[0]
                    )

                    print(
                        f"FINAL | "
                        f"PWM={final['pwm']} | "
                        f"I={final['current']:+.2f} A | "
                        f"Speed={final_speed} | "
                        f"V={final['voltage']:.1f} V | "
                        f"Status=0x{final['status']:08X}",
                        flush=True
                    )

                    try:
                        check_safety(final)

                    except RuntimeError as exc:

                        print(
                            f"Stop observation fault: {exc}",
                            flush=True
                        )

                        print(
                            "Use independent power disconnect; "
                            "continuing bounded observation only.",
                            flush=True
                        )

                        completed = False

                    if (
                        final["pwm"] == 0
                        and abs(final["current"]) <= 0.05
                        and final_speed == 0
                        and final["status"] == IDLE_MASK
                    ):

                        final_verified = True

                        break

                    time.sleep(0.05)

            except Exception as exc:

                print(
                    f"Stop verification error: {exc}",
                    flush=True
                )

            if final_verified:

                print("Final idle state verified.")

            else:

                completed = False

                print(
                    "WARNING: Safe stationary state "
                    "not verified. Use independent "
                    "power disconnect.",
                    flush=True
                )

        f.flush()


# ==================================================
# EXPERIMENT SUMMARY
# ==================================================

total_duration = time.monotonic() - start

print("\n========================================")
print("EXPERIMENT SUMMARY")
print("========================================")
print(f"Completed normally: {completed}")
print(f"Requested duty: {args.duty}%")
print(f"Requested powered duration: {args.duration}s")
print(f"Total elapsed time: {total_duration:.3f}s")
print(f"Total samples: {sample_count}")
print(f"Powered samples: {drive_samples}")
print(f"Missed intervals: {missed_intervals}")
print(f"Data saved to: {filename}")
print("========================================")
