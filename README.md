# Microgravity Joint Friction Experiment

This repository provides the electrical design, firmware, and supporting software for Columbia University's Microgravity Experiment Design project on gravity-dependent motor/joint friction.

The experiment uses a brushed DC motor and a balanced flywheel to characterize how gravity-induced mechanical loading affects friction. Motor effort and angular velocity will be measured at different operating conditions and used to identify Stribeck-type friction parameters.

A Teensy 4.0 handles hardware interfacing and data acquisition, while a Raspberry Pi serves as the development and data logging host. The two communicate over USB Serial. Early motor testing is being developed around the RoboClaw motor controller.

---

## Table of Contents

- [Repository Layout](#repository-layout)
- [Requirements](#requirements)
- [Installation & Package Setup](#installation--package-setup)
- [Usage](#usage)
- [Important Notes](#important-notes)

---

## Repository Layout

```text
microg-joint-friction/
├── electrical/                  # Electrical design and documentation
├── teensy_motor_testing/        # Preliminary firmware and communication tests
│   ├── platformio.ini           # Board, framework, and compiler configuration
│   ├── src/
│   │   └── main.cpp             # Firmware running on the Teensy
│   └── teensy_template.py       # Python script running on the host
├── setup_platformio.sh          # One-time development environment setup
├── .gitignore
└── README.md
```

## Requirements

- Ubuntu 24.04 (development laptop or Raspberry Pi 5)
- Teensy 4.0 and a USB data cable for hardware testing
- Internet access and `sudo` permissions for the initial setup
- Git and access to the GitHub repository

PlatformIO Core 6.2.0, Teensy platform 6.0.0, Teensyduino 1.62, and PySerial 3.5 are the versions used during the initial Pi development and communication tests. No Arduino IDE or VS Code installation is required.

---

## Installation & Package Setup

### Clone the Repository

```bash
git clone git@github.com:andres-permuy/microg-joint-friction.git
cd microg-joint-friction
```

For SSH authentication, use a GitHub SSH key configured on your development machine. See [GitHub SSH setup](https://docs.github.com/en/authentication/connecting-to-github-with-ssh) if needed.

### Initial Setup

Run the setup script once from the repository root as your normal user:

```bash
bash setup_platformio.sh
```

This installs the required Linux packages, creates a local Python virtual environment (`.venv/`), installs PlatformIO and PySerial, downloads the Teensy development packages, and configures USB permissions. The Teensy does not need to be connected, and the script does not upload firmware.

Log out and back in (or reconnect SSH) after the initial setup to apply new group permissions. Unplug and reconnect the Teensy if it was already connected.

### Development Environment

From the repository root, activate the environment in each new terminal:

```bash
source .venv/bin/activate
```

The setup script does not need to be rerun for every development session.

The experiment Raspberry Pi has already been configured. Connect to the apparatus router, then use the existing environment instead of running setup again:

```bash
ssh stribeck@192.168.8.10
cd ~/microg_project/microg-joint-friction
source ../.venv/bin/activate
```

---

## Usage

### Teensy Firmware Development

From the repository root with the virtual environment active:

```bash
cd teensy_motor_testing
```

`src/main.cpp` is the firmware entry point. `setup()` runs once at startup, and `loop()` runs repeatedly. Modify these functions to add Teensy-side logic. Add any firmware library dependencies to `platformio.ini` using `lib_deps` rather than manually installing them on each computer.

Compile the firmware (no Teensy required):

```bash
pio run
```

Connect the Teensy directly to the machine running PlatformIO (the laptop or Pi) using its USB data cable. Verify the connection:

```bash
pio device list
```

**Physically disconnect or independently disarm the motor before uploading test firmware.** Uploading replaces the application firmware currently running on the Teensy:

```bash
pio run -t upload
```

If the uploader waits for the board, briefly press the Teensy's Program button once. The built-in bootloader does not need to be installed again. Only upload when changing firmware or preparing a board that does not have the required application firmware.

### Python Communication

The Python script runs on the host, not on the Teensy. The starter firmware accepts newline-terminated commands and returns one response line per command:

| Command | Response |
|---|---|
| `PING` | `PONG` |
| `STATUS` | `TEENSY_OK` |
| Unrecognized command | `UNKNOWN_COMMAND` |

With the matching firmware running, execute:

```bash
python teensy_template.py
```

The script detects a single Teensy USB Serial device automatically. Expected output:

```text
PING -> PONG
STATUS -> TEENSY_OK
```

If more than one Teensy is connected, list available serial ports and specify the desired one:

```bash
python -m serial.tools.list_ports -v
ls -l /dev/serial/by-id/
python teensy_template.py --port /dev/ttyACM0
```

For the experiment software, prefer the appropriate persistent `/dev/serial/by-id/` path over a fixed `ttyACM` number.

Copy `teensy_template.py` when creating new host-side tests. Add matching command handlers in `src/main.cpp` when new Teensy-side behavior is needed. If only the Python script changes, no firmware upload is required.

For interactive serial debugging, run:

```bash
pio device monitor
```

Close the monitor (`Ctrl+C`) before running Python or uploading firmware. Only one program should use the Teensy's serial interface at a time.

---

> ## Important Notes
>
> - The starter firmware and Python template only test USB communication; they do not actuate the motor or implement sensor acquisition, safety interlocks, or a control loop.
> - Keep the motor independently disarmed during preliminary software testing. Do not upload test firmware during an active experiment.
> - A Teensy powered separately from USB must be wired to avoid backfeeding the host; verify the board's VIN/VUSB arrangement before connecting both supplies.
> - The `.venv/` and `.pio/` directories are machine-specific and should not be committed. PlatformIO manages its compiler, framework, and upload tools separately.
> - The setup script uses PlatformIO's standard Linux udev rules, which grant local users access to supported USB development devices. No `sudo` is required for normal firmware uploads or serial communication.
> - This initial setup targets Ubuntu 24.04; other operating systems have not been validated.

### References

- [PlatformIO: Teensy development platform](https://docs.platformio.org/en/stable/platforms/teensy.html)
- [PlatformIO: Linux USB permissions](https://docs.platformio.org/en/stable/core/installation/udev-rules.html)
- [PySerial documentation](https://pyserial.readthedocs.io/en/latest/)
