# Microgravity Joint Friction Experiment

> **Important**
>
> Install and check the software with the wheel stationary. Each powered pass requires an operator at the guarded fixture with the independent motor-branch switch within reach. Use that switch if drive must be interrupted independently of the Pi.

This repository runs the Pittman motor and flywheel experiment from a Raspberry Pi. Each primary pass spins the wheel to a measured plateau near 500 RPM, releases it and records the coast and standstill. One entry script selects the pass, fixture angle and operating mode. For a new Pi, start with [Installation and Setup](#installation-and-setup).

| Component | Role |
|---|---|
| RoboClaw 2x7A | Drives M1 and reports encoder counts, speed, PWM, motor current, bus voltage and controller status. |
| Teensy 4.0 | Reads the frame-mounted IMU over I²C and the motor-surface thermistor on A0. |
| Raspberry Pi | Opens both USB devices, timestamps the measurements, runs the selected pass and archives its recording. |

---

## Table of Contents

- [Repository Layout](#repository-layout)
- [Requirements](#requirements)
- [Installation and Setup](#installation-and-setup)
- [USB and Sensor Checks](#usb-and-sensor-checks)
- [Teensy Firmware Setup](#teensy-firmware-setup)
- [Performing the Experiment](#performing-the-experiment)
- [Recordings and Replay](#recordings-and-replay)
- [Final Stribeck Figure](#final-stribeck-figure)
- [Troubleshooting](#troubleshooting)

---

## Repository Layout

```text
microg-parabola/
├── run_parabola.py           # Operator entry point
├── parabolas/                # One script per numbered pass
├── acquisition/              # Device checks, capture, release and window review
├── src/                      # Hardware interfaces and sensor conversion
├── config/                   # Hardware readbacks, calibration and the 500 RPM profile
├── setup_roboclaw.sh         # Installs BasicMicro, Python dependencies and USB access
├── setup_platformio.sh       # Builds the Teensy firmware
├── requirements.txt          # Pinned Python runtime
├── requirements-firmware.txt # Pinned PlatformIO build dependencies
├── teensy_motor_testing/     # PlatformIO project and Teensy firmware source
├── model_results/            # Raw CSV, window and fitted model for each pass
└── tests/                    # Hardware-free pass and fault tests
```

## Requirements

- **Host.** The tested Pi 4B runs 64-bit Ubuntu 24.04 and Python 3.12. Run setup under the operator's normal login. First installation needs Git, access to this repository and the package registries, and sudo for any missing OS packages or USB permissions.
- **Motor branch.** The tested apparatus uses the Pittman 9236S009, its M1 quadrature encoder, and a RoboClaw 2x7A running firmware 4.4.9. The 20 V Kungber supply feeds the boost converter. The independent positive-feed switch supplies the RoboClaw and the S5-controlled 10 Ω, 100 W clamp. The Pi and router remain powered when this switch is open.
- **Sensor branch.** Connect the Teensy and RoboClaw to separate Pi USB ports with data cables. The Teensy must have the experiment sensor firmware, the LSM6DS3TR-C fixed to the motor frame and the thermistor attached to the motor surface.
- **Fixture and storage.** The shaft-angle latches are 0°, 90°, 30° and 60°. Use a working guard and independent stop. Allow free space in both `/dev/shm` for the active pass and the output filesystem for the archive. The first 0° ground rehearsal produced about 16 MB of raw data.

The expected persistent RoboClaw settings and fixture reference are tracked in [hardware.yaml](config/hardware.yaml) and [calibration.yaml](config/calibration.yaml). A replacement controller or a remounted IMU requires commissioning against the actual apparatus. The host installer preserves controller settings.

---

## Installation and Setup

### 1. Install Git and clone the branch

Start in a terminal on the Pi, logged in as your normal user. On the team's bench network you can also connect with `ssh stribeck@192.168.8.10`. On a fresh Ubuntu 24.04 installation, install Git and HTTPS certificates first.

```bash
sudo apt-get update
sudo apt-get install -y git ca-certificates
cd ~
git clone --single-branch --branch parabola-experiments https://github.com/andres-permuy/microg-joint-friction.git microg-parabola
cd microg-parabola
```

The HTTPS clone works without a GitHub SSH key. If you already have this branch checked out, open its root and continue with step 2. After the branch merges into the default branch, omit `--branch parabola-experiments` from the clone command.

### 2. Run both setup scripts

From the checkout root, run the following block once. Use your normal login and enter your sudo password if the installers request it.

```bash
./setup_roboclaw.sh && ./setup_platformio.sh
```

| Installer | What it installs and verifies |
|---|---|
| [setup_roboclaw.sh](setup_roboclaw.sh) | Installs the Ubuntu USB and Python prerequisites, sets up `dialout` access and creates `.venv/` in this clone. It runs `.venv/bin/python -m pip install -r requirements.txt` to install the BasicMicro 2.0.10 RoboClaw SDK, pySerial 3.5 and PyYAML 6.0.3. It then checks the SDK methods and runs the offline tests. [Runtime requirements](requirements.txt) |
| [setup_platformio.sh](setup_platformio.sh) | Rechecks the runtime, installs PlatformIO Core 6.2.0 in the same environment, downloads the pinned Teensy toolchain, builds `firmware.hex` and installs the Linux USB rules if needed. Its requirements file includes `requirements.txt`. [Firmware requirements](requirements-firmware.txt) |

Look for `Runtime and offline checks passed.` followed by a successful Teensy build. Building the image leaves the connected Teensy's existing firmware in place. If setup added your user to `dialout`, log out and reconnect before the USB checks. Reconnect the Teensy USB cable if the installer reports new USB rules.

The earlier testing-branch installer ran `motor_velocity_trial_v8_1.py --self-test`, which imported `motor_velocity_trial_v5.py`. Those files are preserved with the [legacy bench tools](https://github.com/andres-permuy/microg-joint-friction/tree/26887be684330b09af44e5320928fae3bb487f18/legacy_code/roboclaw-motor-testing). This branch imports the SDK from its own `.venv/` and uses the tests shipped in this checkout.

### 3. Activate and verify the installation

The entry script selects this checkout’s installed virtual environment even when launched with system `python3`. For direct package and diagnostic commands, activate the environment. For the fresh clone above, the path is `~/microg-parabola`.

```bash
source .venv/bin/activate
python -m pip show basicmicro
python -m pip check
python run_parabola.py --slot 1 --preview
```

Expect `Version: 2.0.10`, a package location under this clone's `.venv/`, and a preview of pass 01 at the 0° latch. Continue with the USB check below. To repeat the software checks later, run `./setup_roboclaw.sh --check-only`.

## USB and Sensor Checks

With the apparatus idle and both devices available, run the combined check.

```bash
ls -l /dev/serial/by-id/
python -m acquisition.check_devices
```

Expect one `usb-Basicmicro_Inc._USB_Roboclaw_2x7A-if00` and one Teensyduino USB Serial device. The check reads five Teensy samples and the RoboClaw's persistent configuration. It prints the IMU specific-force magnitude, A0 count, surface temperature and firmware match, then `USB setup check passed.` It leaves controller warning history intact. With only the sensor branch available, use `python -m acquisition.check_devices --teensy-only`.

A working sensor protocol returns `PONG`, `TEENSY_OK`, `IMU_OK` and 14 fields per sample. When the combined check passes on the installed bench, continue to [Performing the Experiment](#performing-the-experiment).

## Teensy Firmware Setup

Use this step for a replacement Teensy or to install a reviewed firmware change. The first-time setup already built `teensy_motor_testing/.pio/build/teensy40/firmware.hex`. After editing the firmware, rebuild it with `./setup_platformio.sh`.

**To program the board**, first confirm physical standstill, isolate the motor branch with its independent switch, and identify the intended Teensy. The upload replaces the application on that board. Upload the image and check the sensor protocol.

```bash
.venv/bin/pio run -d teensy_motor_testing -e teensy40 -t upload
.venv/bin/python -m acquisition.check_devices --teensy-only
```

Close any serial monitor first. If the uploader asks for Program mode, press the Teensy's Program button once. Complete the combined USB check when the configured RoboClaw is available again.

---

## Performing the Experiment

| Passes | Fixture latch | Measurement |
|---|---|---|
| 1–3 | 0° | Three independent releases, one per pass |
| 4–6 | 90° | Three independent releases, one per pass |
| 7–9 | 30° | Three independent releases, one per pass |
| 10–12 | 60° | Three independent releases, one per pass |
| 13–20 | Latch of the selected primary | One manually selected repeat per backup |

1. **Prepare the fixture.** With the wheel stationary and drive isolated, secure the scheduled latch and close the guard. Confirm the encoder, thermistor, clamp and independent stop are in service. For an authorized pass, power the motor branch and stay at the switch.
2. **Select one pass.** From the checkout root, run `python3 run_parabola.py`. Enter the pass number. Choose **G** for a powered ground rehearsal, **R** for an authorized reduced-gravity pass, or press Enter to preview. A backup prompts for the primary pass (1–12) to repeat. A blank answer leaves the backup unused.
3. **Confirm readiness.** Enter your name and the exact slot and angle shown in the READY prompt. For example, pass 1 requires `READY 1 0`. Preflight checks the stationary fixture under **1 g**. Keep both USB ports free of other tools.
4. **Start the window.** Wait for `Stationary reference acquired`. Enter `START` and press Enter at the intended phase entry, within 60 seconds of that prompt. The Pi timestamps receipt. Ground mode opens a timed 20 s rehearsal. Reduced-g mode also requires a team-approved specific-force ceiling in g. START must be inside that band, and the first band exit closes the window.
5. **Observe completion.** The runner applies 10% duty, releases at the detected plateau or release ceiling, and continues recording through standstill. Enter `END` to close the science window early. An early exit during drive initiates release. Wait for the recording and archive result, and verify physical standstill before isolating drive and changing the latch.

The tested profile uses a 650 RPM release ceiling, 750 RPM hard speed cutoff, 15 s drive cap and command-52 release at 32,768 duty counts/s. The host guards are ±1.78 A, 21.7–24.4 V and 40 °C at the motor surface, with a 50 ms telemetry guard. The measured plateau and stop time are recorded for every pass. Reduced-gravity operation requires separate approval for the apparatus and environment. [Pass configuration](config/release500.json)

## Recordings and Replay

After standstill and archiving, the Pi fits the eligible in-window encoder samples and prints the path to **[model_results/](model_results/README.md)**. Open `model.svg` for the curves and `model.json` for coefficients, model preference and limitations. The same folder holds the input `combined.csv` and `manifest.json`. A screened-out fit carries its exclusion reason. The fitting step can take longer than the 20 s acquisition.

Each attempted pass reserves `recordings/ground/pass_NN/` or `recordings/reduced-g/pass_NN/`. Keep one output root throughout a campaign. Use `--output DIRECTORY` for a separately identified rehearsal series. If you select an already completed ground pass, the menu lets you name a separate ground series before READY. A faulted attempt stays reserved for review.

| File | What to inspect |
|---|---|
| `attempt.json` | Slot, original primary, operator, software revision and RAM staging path |
| `capture/manifest.json` | Outcome, release reason, fault status, final idle verification and phase times |
| `capture/events.jsonl`, `frames.csv`, `combined.csv` | Raw transactions, motor frames and combined encoder/IMU/thermistor samples in the capture directory |
| `archive_sha256.json` | File hashes verified when the RAM recording was copied to disk |
| `window.json` | Window usability, eligible coast duration, measured plateau, stop timing and surface temperature after a completed capture |

After recording ground pass 1, check that the manifest reports `outcome: complete` and `final_idle_verified: true`. Check `usable_window` separately in the window report. To regenerate its model from an older recording, run the same entry script. Replay checks source hashes and reuses an identical published result.

```bash
python run_parabola.py --slot 1 --replay recordings/ground/pass_01/capture
```

New recordings use their captured phase times. Historical ground trials use a simulated 20 s window from the first preflight sample. The IMU measures specific force at the fixture, including vibration. The coast measures net retardation. Isolating mechanical friction or reporting absolute breakaway torque or peak transient bus voltage requires additional evidence. The earlier matched ground campaign and cross-trial validation are maintained on [stribeck_testing](https://github.com/andres-permuy/microg-joint-friction/tree/stribeck_testing).

## Final Stribeck Figure

After the last pass, run the offline analysis from the checkout root. Install the analysis packages once on the computer that will make the figure.

```bash
.venv/bin/python -m pip install -r requirements-analysis.txt
.venv/bin/python make_stribeck_model.py --mode ground
```

For flight data, use `--mode reduced-g`. The script reads every published pass in the selected environment and verifies its checksums. Each eligible release, including a backup, contributes equal weight within its fixture angle. To select a single collection, add `--series recordings/SERIES_NAME`. This also includes nested attempts. A faulted or duplicate recording is listed with its exclusion reason.

Open **Stribeck_Model.svg** in `model_results/ground/` or `model_results/reduced-g/`. The companion **Stribeck_Model.json** lists the input digests, coefficients in angular units, fit flags and errors for each held-out release. A series selection gets its own subfolder. The script prints both output paths. [Ground figure](model_results/ground/Stribeck_Model.svg) · [Ground coefficients and validation](model_results/ground/Stribeck_Model.json)

The four panels plot conditional net retarding torque against forward shaft speed on shared axes. The small signed diagram shows the idealized friction law. For each release, the fit uses encoder position and the local speed from the existing, screened coast window. It integrates the moving loss law twice on the recorded timestamps and estimates an initial position and velocity separately for each release. Each angle gets one set of shared coefficients. The dashed line fits Coulomb and viscous loss alone. Both laws use the same positions. The Stribeck excess can reach zero.

The circles summarize the encoder data. Within each of 20 equal-width speed bins, each release contributes its median local deceleration. The circle is the mean of those medians, and the whisker spans them. The held-out check refits the other releases and predicts each omitted release's binned loss at its measured speeds. Read the error comparison alongside the curves. The transition-coverage flag checks whether the shared speed band reaches from 0.7 to 1.5 times the fitted transition speed. A repeatable dip needs support across releases and measurements on both sides of the transition. Static breakaway, reverse motion and the mechanical share of the measured net torque require separate measurements.

## Troubleshooting

| Symptom | Action |
|---|---|
| Missing USB device or permission denied | Check USB data cables, device power and `ls -l /dev/serial/by-id/`. Run `id -nG` in the current login and check for `dialout`. Use `fuser -v /dev/ttyACM*` to identify any open serial monitor or capture process. |
| Teensy replies `UNKNOWN_COMMAND` or `IMU_NOT_FOUND` | Check the installed sensor firmware for the first reply and the IMU power/I²C connection for the second. Repeat the Teensy-only check. |
| RoboClaw configuration mismatch | Compare the reported field with [hardware.yaml](config/hardware.yaml). Resolve the controller or apparatus mismatch before allocating a pass. |
| Fault, unverified stop or existing pass directory | Use the independent stop as needed, verify physical standstill and preserve the attempt for review. A separately authorized retry uses a backup slot. |
| Archive failed | Keep the Pi powered. Find the RAM path in `attempt.json` and preserve that directory and any partial archive before recovery. Power loss before copying can lose the active recording. |
