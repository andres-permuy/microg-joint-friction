#!/usr/bin/env bash
set -euo pipefail

# Run as your normal user. No controller communication, firmware updates or writes.
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
if [[ $# -gt 1 || ( $# -eq 1 && "$1" != --check-only ) ]]; then
    echo "Usage: $0 [--check-only]" >&2
    exit 2
fi
if [[ ${1:-} != --check-only ]]; then
    if [[ $(id -u) -eq 0 ]]; then
        echo 'Run as your normal user, not root.' >&2
        exit 1
    fi
    sudo apt-get update
    sudo apt-get install -y --no-install-recommends \
        python3-venv ca-certificates usbutils psmisc udev
    if [[ ! -x .venv/bin/python ]]; then
        python3 -m venv .venv
    fi
    .venv/bin/python -m pip install basicmicro==2.0.10 pyserial==3.5
    if ! id -nG | tr ' ' '\n' | grep -qx dialout; then
        sudo usermod -aG dialout "$(id -un)"
        echo 'Log out and back in to activate dialout membership.'
    fi
fi
for tool in lsusb fuser udevadm; do
    command -v "$tool" >/dev/null || { echo "Missing tool: $tool" >&2; exit 1; }
done
.venv/bin/python -m pip check
.venv/bin/python - <<'PY'
import importlib.metadata as m
from basicmicro import Basicmicro
for name, expected in {'basicmicro': '2.0.10', 'pyserial': '3.5'}.items():
    actual = m.version(name)
    print(f'{name}: {actual}')
    if actual != expected:
        raise SystemExit(f'{name}: expected {expected}, got {actual}')
for name in ('Open', 'close', 'ReadVersion', 'ReadEncM1', 'ReadSpeedM1',
             'ReadCurrents', 'ReadPWMs', 'ReadMainBatteryVoltage', 'ReadError',
             'ReadM1MaxCurrent', 'ReadMinMaxMainVoltages', 'GetPWMIdle',
             'GetTimeout', 'ReadEncoderModes', 'ReadPinFunctions', 'DutyM1'):
    if not callable(getattr(Basicmicro, name, None)):
        raise SystemExit(f'Missing SDK method: {name}')
print('Required SDK API: PASS')
PY
.venv/bin/python legacy_code/roboclaw-motor-testing/motor_velocity_trial_v8_1.py --self-test
printf '\nSoftware checks complete. No hardware settings were changed.\n'
printf 'With motor independently disarmed, run read-only V8.1 preflight:\n'
printf '  .venv/bin/python legacy_code/roboclaw-motor-testing/motor_velocity_trial_v8_1.py\n'
