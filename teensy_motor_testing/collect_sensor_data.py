"""Print one CSV row per second from the Teensy's SENSORS_V1 firmware."""

import argparse
import csv
import math
import sys
import time

import serial

from teensy_template import BAUD_RATE, TIMEOUT, find_teensy, send_command


COLUMNS = (
    "sample", "timestamp_us", "imu_present",
    "imu_raw_1", "imu_raw_2", "imu_raw_3", "imu_raw_4", "imu_raw_5", "imu_raw_6",
    "thermistor_a0_counts", "thermistor_a0_c_est",
)


def estimate_temperature_c(counts):
    """Convert A0 using the 12-bit ADC and the project's 10 kΩ NTC divider."""
    if not 0 < counts < 4095:
        return None
    resistance_ratio = counts / (4095 - counts)
    kelvin = 1 / (1 / 298.15 + math.log(resistance_ratio) / 3988)
    return round(kelvin - 273.15, 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", help="Serial device path (auto-detected by default)")
    args = parser.parse_args()

    writer = csv.writer(sys.stdout, lineterminator="\n")
    with serial.Serial(args.port or find_teensy(), BAUD_RATE, timeout=TIMEOUT,
                       write_timeout=TIMEOUT) as teensy:
        time.sleep(1)
        teensy.reset_input_buffer()
        writer.writerow(COLUMNS)
        sys.stdout.flush()

        while True:
            try:
                response = send_command(teensy, "SAMPLE")
                if response == "UNKNOWN_COMMAND":
                    raise SystemExit("The connected firmware does not support SAMPLE.")
                fields = response.split(",")
                if len(fields) != 14:
                    raise ValueError(f"Expected 14 sample fields, got {len(fields)}.")
                temp_c = estimate_temperature_c(int(fields[9]))
            except (RuntimeError, ValueError) as exc:
                print(f"Skipping sample: {exc}", file=sys.stderr)
            else:
                # Preserve the firmware's IMU field order and raw units.
                writer.writerow([*fields[:10], temp_c])
                sys.stdout.flush()

            time.sleep(1)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (serial.SerialException, RuntimeError) as exc:
        raise SystemExit(f"Teensy communication failed: {exc}") from None
