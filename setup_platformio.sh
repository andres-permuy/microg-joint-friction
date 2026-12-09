#!/usr/bin/env bash
set -euo pipefail

# Run once as your normal user on Ubuntu 24.04 (laptop or Raspberry Pi).
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

sudo apt-get update
sudo apt-get install -y --no-install-recommends \
    python3-venv curl ca-certificates libusb-0.1-4 libusb-1.0-0

# Python environment and the versions validated on the experiment Pi.
if [[ ! -x .venv/bin/python ]]; then
    python3 -m venv .venv
fi
.venv/bin/python -m pip install platformio==6.2.0 pyserial==3.5

# Download the Teensy framework, compiler and uploader without a board connected.
.venv/bin/pio pkg install -d teensy_motor_testing

# Build the tracked sensor firmware, but NEVER flash automatically.
# Fail clearly if a stale checkout contains only starter firmware.
for command in SAMPLE IMU_STATUS; do
    if ! grep -Fq "\"$command\"" teensy_motor_testing/src/main.cpp; then
        echo "Missing $command handler: update the sensor firmware source first." >&2
        exit 1
    fi
done
.venv/bin/pio run -d teensy_motor_testing

# Linux USB serial and bootloader access (official PlatformIO rules).
sudo usermod -aG dialout "$(id -un)"
rules=$(mktemp)
trap 'rm -f -- "$rules"' EXIT
curl -fsSL https://raw.githubusercontent.com/platformio/platformio-core/develop/platformio/assets/system/99-platformio-udev.rules -o "$rules"
sudo install -m 0644 "$rules" /etc/udev/rules.d/99-platformio-udev.rules
sudo udevadm control --reload-rules

printf '\nSetup complete. Log out and back in if dialout membership is new.\nReconnect the Teensy if plugged in. Activate with: source .venv/bin/activate\n'
printf 'Firmware compiled, NOT uploaded. Keep motor independently disarmed before uploading.\n'
printf 'Explicit upload: .venv/bin/pio run -d teensy_motor_testing -t upload\n'
printf 'Sensor check: .venv/bin/python teensy_motor_testing/check_sensors.py\n'
