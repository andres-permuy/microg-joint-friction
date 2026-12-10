#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
if (( $# )); then
    echo "Usage: $0" >&2
    exit 2
fi
if (( EUID == 0 )); then
    echo "Run as the operator's normal login user." >&2
    exit 1
fi
# A fresh checkout gets the same acquisition environment as a preprogrammed bench.
./setup_roboclaw.sh
missing=()
for pkg in libusb-0.1-4 libusb-1.0-0; do
    if [[ $(dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null) != "install ok installed" ]]; then
        missing+=("$pkg")
    fi
done
if (( ${#missing[@]} )); then
    sudo apt-get update
    sudo apt-get install -y --no-install-recommends "${missing[@]}"
fi
.venv/bin/python -m pip install -r requirements-firmware.txt
.venv/bin/python -m pip check
.venv/bin/pio run -d teensy_motor_testing -e teensy40

# Use the official rules bundled with the same pinned Core that built the firmware.
rules=$(.venv/bin/python -c 'from importlib.resources import files; print(files("platformio") / "assets/system/99-platformio-udev.rules")')
destination=/etc/udev/rules.d/99-platformio-udev.rules
if ! cmp -s "$rules" "$destination"; then
    sudo install -m 0644 "$rules" "$destination"
    sudo udevadm control --reload-rules
    echo 'Reconnect the Teensy USB cable before the next upload.'
fi
echo 'Teensy firmware built. Upload is a separate operator step described in README.md.'
