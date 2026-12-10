# Microgravity Joint Friction Experiment

> **Important**
>
> Install and check the software with the wheel stationary. Each powered pass requires an operator at the guarded fixture with the independent motor-branch switch within reach. Use that switch if drive must be interrupted independently of the Pi.

This repository runs the Pittman motor and flywheel experiment from a Raspberry Pi. Each primary pass spins the wheel to a measured plateau near 500 RPM, releases it and records the coast and standstill. One entry script selects the pass, fixture angle and operating mode.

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
├── setup_roboclaw.sh         # Installs and checks the experiment runtime
├── setup_platformio.sh       # Builds the Teensy firmware
├── requirements.txt          # Pinned Python runtime
├── requirements-firmware.txt # Optional firmware build dependencies
├── teensy_motor_testing/     # PlatformIO project and Teensy firmware source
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

### Clone on the Pi

Log in to the Pi, for example with `ssh microg-pi`. Run the following in the directory where you want the checkout.

```bash
git clone --single-branch --branch parabola-experiments git@github.com:andres-permuy/microg-joint-friction.git microg-parabola
cd microg-parabola
./setup_roboclaw.sh
```

The clone command uses an SSH key with repository access. For HTTPS, use `https://github.com/andres-permuy/microg-joint-friction.git` as the clone URL. After this branch is merged into the default branch, omit `--branch parabola-experiments` to clone the default. On a new Ubuntu installation that lacks Git, run `sudo apt-get update` and `sudo apt-get install git` first. For an existing checkout of this branch, start with `./setup_roboclaw.sh` in its root.

Setup creates `.venv/` **inside this clone**, installs BasicMicro 2.0.10, pySerial 3.5 and PyYAML 6.0.3, checks the SDK methods and configuration, and runs the offline test suite. Look for `Runtime and offline checks passed.` If setup adds your account to `dialout`, log out of the Pi and start a new login before opening either USB port.

### Check the environment

In each new terminal, run these commands from the checkout root.

```bash
source .venv/bin/activate
python run_parabola.py --slot 1 --preview
```

The preview should show pass 01, the 0° latch and a nominal 500 RPM release. To repeat just the software checks, run `./setup_roboclaw.sh --check-only`.

## USB and Sensor Checks

With the apparatus idle and both devices available, run the combined check.

```bash
ls -l /dev/serial/by-id/
python -m acquisition.check_devices
```

Expect one `usb-Basicmicro_Inc._USB_Roboclaw_2x7A-if00` and one Teensyduino USB Serial device. The check reads five Teensy samples and the RoboClaw's persistent configuration. It prints the IMU specific-force magnitude, A0 count, surface temperature and firmware match, then `USB setup check passed.` It leaves controller warning history intact. With only the sensor branch available, use `python -m acquisition.check_devices --teensy-only`.

A working sensor protocol returns `PONG`, `TEENSY_OK`, `IMU_OK` and 14 fields per sample. A board that passes this check is ready for acquisition with the runtime installation above.

## Teensy Firmware Setup

Use this section for a replacement Teensy or to rebuild the tracked sensor firmware. The PlatformIO installer also sets up the runtime, so it can run directly in a fresh clone.

```bash
./setup_platformio.sh
```

This installs PlatformIO Core 6.2.0, builds the pinned `teensy40` environment and installs the Core's Linux USB rules if needed. The firmware image is `teensy_motor_testing/.pio/build/teensy40/firmware.hex`. Building leaves the connected board's firmware intact.

**To program the board**, first confirm physical standstill, isolate the motor branch with its independent switch, and identify the intended Teensy. The upload replaces the application on that board. Reconnect its USB cable if setup installed new rules. Upload the image and check the sensor protocol.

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
2. **Select one pass.** From the activated environment, run `python run_parabola.py`. Enter the pass number. Choose **G** for a powered ground rehearsal, **R** for an authorized reduced-gravity pass, or press Enter to preview. A backup prompts for the primary pass (1–12) to repeat. A blank answer leaves the backup unused.
3. **Confirm readiness.** Enter your name and the exact slot and angle shown in the READY prompt. For example, pass 1 requires `READY 1 0`. Preflight checks the stationary fixture under **1 g**. Keep both USB ports free of other tools.
4. **Start the window.** Wait for `Stationary reference acquired`. Enter `START` and press Enter at the intended phase entry, within 60 seconds of that prompt. The Pi timestamps receipt. Ground mode opens a timed 20 s rehearsal. Reduced-g mode also requires a team-approved specific-force ceiling in g. START must be inside that band, and the first band exit closes the window.
5. **Observe completion.** The runner applies 10% duty, releases at the detected plateau or release ceiling, and continues recording through standstill. Enter `END` to close the science window early. An early exit during drive initiates release. Wait for the recording and archive result, and verify physical standstill before isolating drive and changing the latch.

The tested profile uses a 650 RPM release ceiling, 750 RPM hard speed cutoff, 15 s drive cap and command-52 release at 32,768 duty counts/s. The host guards are ±1.78 A, 21.7–24.4 V and 40 °C at the motor surface, with a 50 ms telemetry guard. The measured plateau and stop time are recorded for every pass. Reduced-gravity operation requires separate approval for the apparatus and environment. [Pass configuration](config/release500.json)

## Recordings and Replay

Each attempted pass reserves `recordings/ground/pass_NN/` or `recordings/reduced-g/pass_NN/`. Keep one output root throughout a campaign. Use `--output DIRECTORY` for a separately identified rehearsal series.

| File | What to inspect |
|---|---|
| `attempt.json` | Slot, original primary, operator, software revision and RAM staging path |
| `capture/manifest.json` | Outcome, release reason, fault status, final idle verification and phase times |
| `capture/events.jsonl`, `frames.csv`, `combined.csv` | Raw transactions, motor frames and combined encoder/IMU/thermistor samples in the capture directory |
| `archive_sha256.json` | File hashes verified when the RAM recording was copied to disk |
| `window.json` | Window usability, eligible coast duration, measured plateau, stop timing and surface temperature after a completed capture |

After recording ground pass 1, check that the manifest reports `outcome: complete` and `final_idle_verified: true`. Check `usable_window` separately in the window report. To replay that recording from the default location, run the same entry script.

```bash
python run_parabola.py --slot 1 --replay recordings/ground/pass_01/capture
```

New recordings use their captured phase times. Historical ground trials use a simulated 20 s window from the first preflight sample. The IMU measures specific force at the fixture, including vibration. The coast measures net retardation. Isolating mechanical friction or reporting absolute breakaway torque or peak transient bus voltage requires additional evidence. Ground data and model fitting are maintained on [stribeck_testing](https://github.com/andres-permuy/microg-joint-friction/tree/stribeck_testing).

## Troubleshooting

| Symptom | Action |
|---|---|
| Missing USB device or permission denied | Check USB data cables, device power and `ls -l /dev/serial/by-id/`. Run `id -nG` in the current login and check for `dialout`. Use `fuser -v /dev/ttyACM*` to identify any open serial monitor or capture process. |
| Teensy replies `UNKNOWN_COMMAND` or `IMU_NOT_FOUND` | Check the installed sensor firmware for the first reply and the IMU power/I²C connection for the second. Repeat the Teensy-only check. |
| RoboClaw configuration mismatch | Compare the reported field with [hardware.yaml](config/hardware.yaml). Resolve the controller or apparatus mismatch before allocating a pass. |
| Fault, unverified stop or existing pass directory | Use the independent stop as needed, verify physical standstill and preserve the attempt for review. A separately authorized retry uses a backup slot. |
| Archive failed | Keep the Pi powered. Find the RAM path in `attempt.json` and preserve that directory and any partial archive before recovery. Power loss before copying can lose the active recording. |
