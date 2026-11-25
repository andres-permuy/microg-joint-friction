"""Starter host-side script for communicating with a Teensy 4.0 over USB."""

import argparse
import time

import serial
from serial.tools import list_ports

BAUD_RATE = 115200  # Nominal setting; native USB Serial is not a UART.
TIMEOUT = 2.0       # Seconds
TEENSY_USB_ID = (0x16C0, 0x0483)  # Teensyduino USB Serial


def find_teensy():
    """Find one Teensy in USB Serial mode without hardcoding ttyACM0."""
    ports = [p.device for p in list_ports.comports()
             if (p.vid, p.pid) == TEENSY_USB_ID]
    if len(ports) != 1:
        raise RuntimeError(
            f"Expected one Teensy USB Serial device, found {len(ports)}. "
            "Use --port to select a device explicitly."
        )
    return ports[0]


def send_command(teensy, command):
    """Send a newline-terminated command and read one response line."""
    teensy.write(f"{command}\n".encode("ascii"))
    response = teensy.readline()
    if not response.endswith(b"\n"):
        raise RuntimeError(f"No complete response to {command!r} before timeout.")
    return response.decode("ascii").strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", help="Serial device path (auto-detected by default)")
    args = parser.parse_args()

    port = args.port or find_teensy()
    with serial.Serial(port, BAUD_RATE, timeout=TIMEOUT,
                       write_timeout=TIMEOUT) as teensy:
        time.sleep(1)
        teensy.reset_input_buffer()

        # Add experiment-specific host logic here. Keep the motor disarmed
        # until separate motor-control firmware and safety checks are ready.
        for command, expected in [("PING", "PONG"), ("STATUS", "TEENSY_OK")]:
            response = send_command(teensy, command)
            print(f"{command} -> {response}")
            if response != expected:
                raise RuntimeError(f"Expected {expected!r}, got {response!r}.")


if __name__ == "__main__":
    try:
        main()
    except (serial.SerialException, RuntimeError, UnicodeError) as exc:
        raise SystemExit(f"Teensy communication failed: {exc}") from None
