# Microgravity Joint Friction — Stribeck Testing

Modular Python development package for the Columbia Microgravity Experiment
Design course. The experiment compares rotary motor losses at matched speeds
under different gravity-induced bearing loading directions. Earth-based
orientation tests do not change the magnitude of gravity.

## Repository organization

New development takes place at the repository root on `stribeck_testing`.

```text
config/                    YAML hardware, calibration and test parameters
src/                       Reusable Python modules
src/tests/                 Offline tests and later hardware validation scripts
results/                   Raw data, calibration records, and generated analysis
sources/                   Reference documents and protocol notes
requirements-stribeck.txt  Pinned Python runtime dependencies
```

The existing `setup_platformio.sh`, `setup_roboclaw.sh`, `teensy_motor_testing/`,
`roboclaw-motor-testing/`, and hardware/reference folders remain available during
migration. Do not delete them until their functionality and installer references
have been migrated and any raw data is backed up. A branch is not a separate
repository; tracked deletions will propagate when merged.

## Environment

Known-working Pi baseline: Ubuntu 24.04.5 ARM64, Python 3.12.3,
BasicMicro 2.0.10, PySerial 3.5, RoboClaw firmware 4.4.9, PlatformIO 6.2.0,
Teensy platform 6.0.0. The Teensy sensor application supports PING, STATUS,
IMU_STATUS, and SAMPLE (14 CSV fields). Phase 0 adds PyYAML 6.0.3 only;
this pin is validated offline, pending installation and checks on the Pi.

From the repository root, reuse the existing environment:

```bash
source .venv/bin/activate
python -m pip show PyYAML
python -m pip install -r requirements-stribeck.txt
python -m pip check
python -m unittest discover -s src/tests -p 'test_config.py' -v
```

The install command requires package availability (Internet or a local wheel
cache). Do not use system Python, `sudo pip`, or upgrade existing packages.
Phase 0 neither accesses hardware nor changes firmware or controller settings.
If a fresh Pi needs setup, use the existing installers while their legacy
paths remain intact, then install the requirements above.

## Configuration contract

- `hardware.yaml`: documented nominal physical values and verified December 8
  controller readbacks. The current/voltage guard values reproduce the last
  clean V8.1 preflight; they are not authorization for powered tests.
- `testing.yaml`: requested acquisition rates and initial diagnostic duration.
  Actual measurement freshness, synchronization and throughput are unverified.
- `calibration.yaml`: independent calibration values. `null` means unknown,
  not zero or unity. Populate only with measured values and retain evidence.
  Current gain may include a sign correction when independently validated.

Use `from src.config_loader import load_config` when running from the repository
root, for example:

```python
from src.config_loader import load_config

hardware = load_config("hardware")
calibration = load_config("calibration")
testing = load_config("testing")
```

The default YAML directory is resolved relative to the loader, not the working
directory. An optional explicit `config_dir` supports isolated tests and future
run snapshots. Missing keys, unknown keys, duplicate keys, wrong types, nonfinite
values and selected inconsistent bounds raise `ConfigError`. Add new fields and
the corresponding validation/tests together. The loader is not a hardware
interlock; Phase 0 explicitly rejects enabling motion in YAML.

## Development conventions

Use PEP 8 naming, type hints where useful, short docstrings with Args/Returns/
Raises when applicable, and concise comments explaining logical steps. Avoid
unused helpers and unnecessary abstractions. Keep one serial owner per device;
IMU and thermistor processing must share the same Teensy interface. Preserve
raw signed current, counts, status and timestamps alongside converted values.
Use actual units in field names. Use Python's standard library where sufficient.

Run offline tests before hardware tests. Store each live run in a distinct
results directory with configuration, timestamps, commit and outcome. Preserve
raw logs and failures; inspect staged files before committing and back up data
off the Pi. No automatic firmware flash, settings write, or motor command is
performed by this foundation.

## Roadmap

0. Configuration and package foundation (this phase).
1. Read-only RoboClaw and Teensy interfaces.
2. IMU characterization.
3. Thermistor characterization.
4. Motor instrumentation and independent calibration.
5. Motor control and qualified stopping.
6. Steady-state detection.
7. Combined acquisition and timing.
8. Friction analysis with measurement uncertainty.
9. Automated experiment lifecycle.
10. Final `experiment_scripts/` entry points using the reusable modules.

Motor-on work requires independent isolation, guarding, clamp/stop qualification
and lab approval. Current sign/accuracy, encoder calibration, high-speed release,
and the small bus-voltage margin remain open issues. Do not interpret raw bus
or uncalibrated controller current as verified shaft torque.
