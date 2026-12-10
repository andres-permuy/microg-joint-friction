#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
if (( $# > 1 )) || [[ -n ${1:-} && $1 != --check-only ]]; then
    echo "Usage: $0 [--check-only]" >&2
    exit 2
fi
if [[ ${1:-} != --check-only ]]; then
    if (( EUID == 0 )); then
        echo "Run as the operator's normal login user. The script uses sudo for system changes." >&2
        exit 1
    fi
    missing=()
    for pkg in python3-venv ca-certificates usbutils psmisc udev; do
        if [[ $(dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null) != "install ok installed" ]]; then
            missing+=("$pkg")
        fi
    done
    if (( ${#missing[@]} )); then
        sudo apt-get update
        sudo apt-get install -y --no-install-recommends "${missing[@]}"
    fi
    if [[ ! -x .venv/bin/python ]]; then
        python3 -m venv .venv
    fi
    .venv/bin/python -m pip install -r requirements.txt
    operator=$(id -un)
    if [[ " $(id -nG "$operator") " != *" dialout "* ]]; then
        sudo usermod -aG dialout "$operator"
    fi
    if [[ " $(id -nG) " != *" dialout "* ]]; then
        echo 'Start a new login session before checking USB devices.'
    fi
fi

if [[ ! -x .venv/bin/python ]]; then
    echo "Create the environment with ./setup_roboclaw.sh first." >&2
    exit 1
fi
.venv/bin/python -m pip check
.venv/bin/python - <<'PY'
from importlib.metadata import version
from pathlib import Path
from basicmicro import Basicmicro
from acquisition import motor
from acquisition.combined import configs, check_envelope

for line in Path('requirements.txt').read_text().splitlines():
    if line.strip() and not line.startswith('#'):
        package, expected = line.strip().split('==')
        actual = version(package)
        if actual != expected:
            raise SystemExit(f'{package} {actual} installed, expected {expected}')
        print(f'{package} {actual}')
for method in (*motor.EXPECTED, *motor.READS, 'Open', 'close', 'GetDefaultAccels', 'DutyM1', 'DutyAccelM1'):
    if not callable(getattr(Basicmicro, method, None)):
        raise SystemExit(f'SDK is missing {method}')
check_envelope(configs())
PY
.venv/bin/python -m unittest discover -s tests -v
echo 'Runtime and offline checks passed.'
