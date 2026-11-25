# Hardware Guide

This guide provides a quick reference for the hardware used in the Columbia Microgravity Experiment Design joint-friction characterization apparatus. It indexes the datasheets, pinouts, communication interfaces and operating limits relevant to wiring, firmware development and experimental data acquisition.

> **IMPORTANT:** This is a reference guide, not a released wiring schematic or a set of approved operating limits. Verify the actual component markings, board revisions and current schematic before wiring or energizing the motor. Datasheet maximum ratings are not operating setpoints. Project settings and calculated values are identified separately from manufacturer specifications.

---

## Table of Contents

| Hardware | Role | Primary documentation |
|---|---|---|
| [Opal (GL-SFT1200)](#opal-gl-sft1200) | Local network and SSH access | [Product page](https://www.gl-inet.com/en-us/products/gl-sft1200), [Opal datasheet](./sft1200_datasheet_20240301%281%29.pdf) |
| [Raspberry Pi 5](#raspberry-pi-5) | Host computer and data logging | [Specifications](https://www.raspberrypi.com/products/raspberry-pi-5/) |
| [Teensy 4.0](#teensy-40) | Embedded control and acquisition | [PJRC product page](https://www.pjrc.com/store/teensy40.html), [pinout card](https://www.pjrc.com/teensy/card10a_rev2_web.pdf) |
| [Pittman 9236S009-SP](#pittman-9236s009-sp) | Brushed DC motor and encoder | [Datasheet](./Ametek_Pittman_9236S009%281%29.pdf), [product page](https://servocomponents.com/products/ametek-haydon-kerk-pittman-9236s009-sp) |
| [RoboClaw 2x7A](#roboclaw-2x7a) | Motor control and encoder/current feedback | [Datasheet](./roboclaw_datasheet_2x7A%281%29.pdf), [user manual](./roboclaw_user_manual%281%29.pdf) |
| [IRLZ44N](#irlz44n) | Regenerative brake-resistor switching | [Datasheet](./Datasheet%20IRLZ44NPbF%20-%20infineon-irlz44npbf-datasheet-en.pdf), [product page](https://www.infineon.com/part/IRLZ44N) |
| [LM393](#lm393) | Analog voltage comparison / clamp threshold | [Datasheet](./LM393B%2C%20LM2903B%2C%20LM193%2C%20LM293%2C%20LM393%20and%20LM2903%20Dual%20Comparators%20datasheet%20%28Rev.%20AH%29%20-%20lm393.pdf), [product page](https://www.ti.com/product/LM393) |
| [Adafruit LSM6DS3TR-C](#adafruit-lsm6ds3tr-c) | Acceleration and angular velocity | [Product page](https://www.adafruit.com/product/4503), [pinouts](https://learn.adafruit.com/adafruit-lsm6ds3tr-c-6-dof-accel-gyro-imu/pinouts) |
| [Integration quick reference](#integration-quick-reference) | Interface and electrical compatibility | Component references above |
| [Documentation notes](#documentation-notes) | Model discrepancies and files | Local datasheet index |

---

## Opal (GL-SFT1200)

GL.iNet AC1200 travel router providing a local network between the operator laptop and the Raspberry Pi.

| Specification | Value |
|---|---|
| Power input | 5 V / 3 A, USB-C |
| Power consumption | <6 W (manufacturer specification) |
| Ethernet | 1 WAN, 2 LAN; 10/100/1000 Mbps |
| Wi-Fi | 2.4 GHz: up to 300 Mbps; 5 GHz: up to 867 Mbps |
| USB | 1 × USB 2.0 Type-A |
| CPU / RAM / flash | SF19A28 dual-core 1 GHz / 128 MB / 128 MB |
| Operating temperature | 0–40 °C |
| Dimensions / mass | 118 × 85 × 30 mm / 145 g |

**Project configuration (bench setup):** router LAN `192.168.8.1/24`; Raspberry Pi static Ethernet `192.168.8.10/24`; DHCP pool `192.168.8.100–192.168.8.249`. Laptop connects via Wi-Fi and the Pi connects to a LAN port via Ethernet. SSH: `ssh stribeck@192.168.8.10`. These are project settings, not fixed product requirements.

**Documentation:** [GL.iNet product specifications](https://www.gl-inet.com/en-us/products/gl-sft1200) · [Opal datasheet](./sft1200_datasheet_20240301%281%29.pdf) · [Hardware specifications (p. 3)](./sft1200_datasheet_20240301%281%29.pdf#page=3) · [Ports, power and environment (p. 5)](./sft1200_datasheet_20240301%281%29.pdf#page=5) · [Board pinout (p. 6)](./sft1200_datasheet_20240301%281%29.pdf#page=6) · [GL.iNet firmware documentation](https://dl.gl-inet.com/?model=sft1200).

Datasheet revision: 20230301 (as printed in the PDF; the filename contains 20240301).

---

## Raspberry Pi 5

Host computer for experiment orchestration, USB communication, firmware compilation/uploading and data logging. Replaces the original Pi 4B after its USB hardware failure.

| Specification | Value |
|---|---|
| CPU | BCM2712, quad-core Arm Cortex-A76, 2.4 GHz |
| Recommended power | 5 V / 5 A USB-C with PD support |
| USB | 2 × USB 3.0, 2 × USB 2.0 |
| Network | Gigabit Ethernet, dual-band 802.11ac Wi-Fi |
| Storage | microSD (existing Ubuntu installation) |
| GPIO | 40-pin header, 3.3 V logic |

**Project configuration:** Ubuntu 24.04 LTS (ARM64); static IP `192.168.8.10`; PlatformIO Core 6.2.0 and PySerial 3.5 verified in `~/microg_project/.venv`. Teensy connects via USB. For setup and development, see the [repository README](../README.md).

**Integration note:** A 5 V / 3 A source can operate the Pi 5, but the default downstream USB current limit is 600 mA in that case. Use an adequately rated supply and verify voltage at the Pi under motor load; the RoboClaw's 5 V / 1 A BEC is not a suitable Pi supply. Active cooling is recommended for sustained heavy workloads.

**Documentation:** [Product specifications](https://www.raspberrypi.com/products/raspberry-pi-5/) · [Hardware and power documentation](https://www.raspberrypi.com/documentation/computers/raspberry-pi.html) · [Single-board computer interfaces](https://www.raspberrypi.com/documentation/computers/sbcs.html).

---

## Teensy 4.0

Microcontroller responsible for hardware interfacing, acquisition and motor-controller commands. The Pi runs Python; the Teensy runs C++ firmware built with PlatformIO.

| Specification | Value |
|---|---|
| MCU | NXP i.MX RT1062, Arm Cortex-M7, 600 MHz |
| Flash / RAM | 2 MB flash (approx. 1.94 MB usable), 1 MB RAM (512 KB tightly coupled) |
| VIN | 3.6–5.5 V; USB supplies nominal 5 V |
| Logic and ADC input | 0–3.3 V; **not 5 V tolerant** |
| 3.3 V output | 250 mA recommended maximum external load |
| Interfaces | USB device, 7 UART, 3 I2C, 3 SPI |
| I/O | 40 signal pins, 14 analog inputs |

### Common pin assignments

| Interface | Teensy pin(s) | Function |
|---|---|---|
| USB Serial (`Serial`) | Micro-USB connector | Pi ↔ Teensy |
| UART (`Serial1`) | 0 RX, 1 TX | Candidate for RoboClaw packet serial |
| I2C (`Wire`) | 18 SDA, 19 SCL | Candidate for IMU |
| SPI (`SPI`) | 11 MOSI, 12 MISO, 13 SCK, 10 default CS | Optional SPI peripherals |
| Analog inputs | A0–A9 (14–23), A10–A13 (underside) | Conditioned sensor inputs |
| Onboard LED | 13 | Basic diagnostics (shared with SCK) |

These are default peripheral pin functions, not a finalized project pin allocation. Confirm against the current schematic and firmware before assigning pins. If externally powering VIN while USB is connected, follow PJRC's VUSB/VIN isolation instructions; do not tie independent 5 V supplies together.

**Development:** `board = teensy40`, `framework = arduino`, `upload_protocol = teensy-cli`. USB serial works independently of hardware UARTs. Use `/dev/serial/by-id/` for a persistent device path on Linux.

**Documentation:** [PJRC specifications and power notes](https://www.pjrc.com/store/teensy40.html) · [Front pinout PDF](https://www.pjrc.com/teensy/card10a_rev2_web.pdf) · [Back pinout PDF](https://www.pjrc.com/teensy/card10b_rev1_web.pdf) · [Hardware UART reference](https://www.pjrc.com/teensy/td_uart.html) · [PlatformIO board reference](https://docs.platformio.org/en/latest/boards/teensy/teensy40.html).

---

## Pittman 9236S009-SP

AMETEK Haydon Kerk Pittman Series 9000 LO-COG brushed DC motor with incremental encoder. The supplied datasheet identifies the configuration as **9236S009-R1-SP**. The figures below use that PDF as the reference, subject to confirming the physical motor's exact suffix.

### Electrical and mechanical specifications

| Parameter | Datasheet value | SI equivalent / notes |
|---|---|---|
| Nominal supply voltage | 24 V DC | Performance curve at 24 V |
| Continuous torque | 9.5 oz-in | 0.0671 N·m |
| Speed at continuous torque | 3,980 rpm | 416.8 rad/s |
| Current at continuous torque | 1.8 A | Motor current |
| Continuous output power | 28 W | Mechanical output |
| No-load speed | 4,820 rpm | 504.8 rad/s |
| No-load current | 0.16 A | Nominal |
| Peak torque | 62 oz-in | 0.438 N·m; theoretical |
| Peak current | 9.6 A | Theoretical, not continuous |
| Torque constant Kt | 6.49 oz-in/A | 0.0458 N·m/A |
| Voltage constant Ke | 4.8 V/krpm | 0.0458 V·s/rad |
| Terminal resistance | 2.49 Ω | |
| Inductance | 2.6 mH | |
| Coulomb friction torque | 0.8 oz-in | 0.00565 N·m |
| Viscous damping factor | 0.053 oz-in/krpm | 3.57 × 10⁻⁶ N·m·s/rad |
| Rotor inertia | 0.001 oz-in-s² | 7.06 × 10⁻⁶ kg·m² |
| Motor constant | 4.11 oz-in/√W | 0.0290 N·m/√W |
| Time constants | Electrical 1.1 ms; mechanical 8.4 ms; thermal 14 min | |
| Thermal resistance / max winding temperature | 14 °C/W / 155 °C | Winding limit, not case temperature |
| Bearing / gearing | Ball bearing / no gearbox | Direct drive |
| Body / mass | Ø40.13 mm frame; 3.716 in overall body length; 16 oz | Approx. 94.4 mm length; 454 g |
| Shaft diameter | 3.965–3.972 mm | Engineering drawing, p. 2 |

Source: [Motor datasheet p. 1](./Ametek_Pittman_9236S009%281%29.pdf#page=1), [drawing p. 2](./Ametek_Pittman_9236S009%281%29.pdf#page=2), [24 V performance curve p. 3](./Ametek_Pittman_9236S009%281%29.pdf#page=3). Nominal values are at 25 °C. SI conversions: 1 oz-force·in = 0.00706155 N·m; 1 rpm = 2π/60 rad/s; 1 krpm = 104.7198 rad/s. Divide quantities expressed per krpm by 104.7198 after converting torque units. These are calculated equivalents, not measured apparatus parameters.

### Encoder (E30B)

| Wire color | Function |
|---|---|
| Red | Vcc |
| Black | Encoder ground |
| Yellow | Channel A |
| Blue | Channel B |
| Green | Index |

Encoder specification: 500 CPR, three output channels. See the [wiring drawing, p. 2](./Ametek_Pittman_9236S009%281%29.pdf#page=2). The drawing does not state the encoder supply voltage or output-driver type; confirm the E30B variant before applying power. If 500 CPR refers to quadrature cycles per revolution and all four edges are counted, the decoded resolution is 2,000 counts/rev. Verify by manually rotating one revolution with the motor disarmed before using this conversion in software.

### Experimental notes

- Motor speed conversion: `rpm = measured_counts_per_second × 60 / verified_counts_per_rev`.
- Electromagnetic torque estimate: `T_em = Kt × I_motor`; this is not net shaft torque or a direct friction measurement. Account for inertia, external load and other losses when identifying friction.
- The datasheet curve is at 24 V; do not apply its speed values directly to the earlier 18 V bench supply.
- The reseller [product listing](https://servocomponents.com/products/ametek-haydon-kerk-pittman-9236s009-sp) lists 4,913 rpm no-load and 61.8 oz-in peak torque. The PDF lists 4,820 rpm and 62 oz-in respectively. Keep the PDF values as the provisional model reference; confirm the ordered variant and measure the actual motor before calibration.

---

## RoboClaw 2x7A

BasicMicro dual-channel regenerative brushed DC motor controller. Provides motor actuation, quadrature feedback and motor-current measurements.

| Specification | Value |
|---|---|
| Main battery input | 6–34 V DC (34 V maximum, including regenerative excursions) |
| Logic battery input | 6–34 V DC, optional |
| Continuous current | 7.5 A per channel (adequate cooling required) |
| Peak current | 15 A per channel (temperature-limited) |
| BEC output | 5 V, 1 A total available for external devices |
| Control inputs / outputs | Inputs tolerate up to 5 V; outputs 3.3 V |
| Encoder counter / maximum decoding rate | 32-bit; 9.8 million PPS |
| UART | TTL serial, 8N1; datasheet maximum 460,800 bit/s |
| Modes | Packet serial, simple serial, analog, RC; USB configuration/control |
| Thermal protection | Current derates from 85 °C to zero at 100 °C (datasheet p. 15) |

Source: [2x7A datasheet pp. 2–3](./roboclaw_datasheet_2x7A%281%29.pdf#page=2), [electrical specifications p. 15](./roboclaw_datasheet_2x7A%281%29.pdf#page=15), [BasicMicro product page](https://www.basicmicro.com/Roboclaw-2x7A-Motor-Controller_p_55.html).

### Connections

| Terminal | Function |
|---|---|
| B+ / B− | Main DC bus positive / negative |
| M1A / M1B | Motor channel 1 outputs |
| M2A / M2B | Motor channel 2 outputs |
| EN1 A/B | Channel 1 encoder A/B |
| EN2 A/B | Channel 2 encoder A/B |
| Encoder + / − | 5 V BEC / ground |
| S1 | UART RX (controller receives) |
| S2 | UART TX (controller transmits) |
| S3–S5 | Configurable auxiliary functions: E-stop, voltage clamp, and home/limit where supported |
| LB IN | Optional logic battery input |

Each S1–S5 row has three pins: **board edge = I/O, center = +5 V, inner = GND**. Refer to [datasheet pp. 5–6](./roboclaw_datasheet_2x7A%281%29.pdf#page=5) for the orientation diagram. For Teensy UART, cross TX/RX and share signal ground; do not connect the BEC 5 V to a Teensy signal pin or tie it to another powered 5 V rail. Check the configured auxiliary pin function before connecting the clamp or interlock.

### Packet serial quick reference

Packet serial supports bidirectional commands, CRC16 and address selection. Manual default address is `0x80` (128), default baud is 2400; use the actual Motion Studio configuration in firmware. The Teensy USB serial link is separate from this UART.

| Function | Command ID | Manual page |
|---|---:|---|
| Read M1 encoder count | 16 | [71](./roboclaw_user_manual%281%29.pdf#page=71) |
| Read M1 encoder speed | 18 | [71](./roboclaw_user_manual%281%29.pdf#page=71) |
| Reset encoder counters | 20 | [72](./roboclaw_user_manual%281%29.pdf#page=72) |
| Read firmware version | 21 | [72](./roboclaw_user_manual%281%29.pdf#page=72) |
| Read main battery voltage | 24 | [72](./roboclaw_user_manual%281%29.pdf#page=72) |
| Read motor PWM | 48 | [73](./roboclaw_user_manual%281%29.pdf#page=73) |
| Read motor currents (10 mA/count) | 49 | [74](./roboclaw_user_manual%281%29.pdf#page=74) |
| Read temperature | 82 | [75](./roboclaw_user_manual%281%29.pdf#page=75) |
| Read status/error flags | 90 | [76](./roboclaw_user_manual%281%29.pdf#page=76) |
| Set serial timeout | 14 | [79](./roboclaw_user_manual%281%29.pdf#page=79) |
| Set M1 maximum current | 133 | [88](./roboclaw_user_manual%281%29.pdf#page=88) |
| Save settings to NVM | 94 | [90](./roboclaw_user_manual%281%29.pdf#page=90) |
| M1 signed duty | 32 | [93](./roboclaw_user_manual%281%29.pdf#page=93) |
| M1 signed speed | 35 | [95](./roboclaw_user_manual%281%29.pdf#page=95) |

Verify command availability against installed controller firmware. Motor current is not battery current; the manual describes PWM-on sampling and approximately 50 ms averaging (p. 11). The 10 mA reporting increment is not an accuracy or sample-rate guarantee.

### Essential documentation

| Topic | Reference |
|---|---|
| Hardware / headers / electrical ratings | [Datasheet pp. 4–7](./roboclaw_datasheet_2x7A%281%29.pdf#page=4), [p. 15](./roboclaw_datasheet_2x7A%281%29.pdf#page=15) |
| Safety, fusing, current interpretation | [User manual pp. 8–14](./roboclaw_user_manual%281%29.pdf#page=8) |
| Motion Studio and configuration | [pp. 16–32](./roboclaw_user_manual%281%29.pdf#page=16) |
| Voltage limits and auxiliary inputs | [pp. 34–35](./roboclaw_user_manual%281%29.pdf#page=34) |
| Wiring and regenerative return path | [pp. 40–43](./roboclaw_user_manual%281%29.pdf#page=40) |
| Voltage clamping circuit and testing | [pp. 44–45](./roboclaw_user_manual%281%29.pdf#page=44) |
| Encoders and tuning | [pp. 53–57](./roboclaw_user_manual%281%29.pdf#page=53) |
| Packet serial, CRC and wiring | [pp. 64–69](./roboclaw_user_manual%281%29.pdf#page=64) |
| Complete packet command reference | [pp. 70–102](./roboclaw_user_manual%281%29.pdf#page=70) |

Additional resources: [BasicMicro downloads](https://www.basicmicro.com/downloads_ep_45-1.html) · [Official code libraries](https://github.com/basicmicro) · [Application notes](https://resources.basicmicro.com/).

> Keep an independent motor disarm/positive-side disconnect and properly designed regenerative energy path. Never disconnect B− while USB or other ground connections remain, or disconnect the motor while running. Verify encoder direction before enabling closed-loop control. Set motor current/voltage limits for the actual motor rather than using controller maximums as targets.

---

## IRLZ44N

Infineon IRLZ44NPbF logic-level N-channel MOSFET; reference for the brake-resistor switching circuit. Verify the fitted device, as earlier prototypes discussed an IRLZ34N instead.

| Specification | Value |
|---|---|
| Package / pinout | TO-220; 1 Gate, 2 Drain (also metal tab), 3 Source |
| VDS breakdown rating | 55 V min |
| VGS absolute maximum | ±16 V |
| Continuous drain current | 47 A at case 25 °C; 33 A at case 100 °C (VGS = 10 V) |
| RDS(on), max | 22 mΩ at VGS = 10 V, ID = 25 A |
| RDS(on), max at logic drive | 25 mΩ at 5 V / 25 A; 35 mΩ at 4 V / 21 A |
| Gate threshold | 1–2 V at ID = 250 µA |
| Total gate charge | 48 nC max (5 V gate, 25 A drain, 44 V drain-source test conditions) |
| Max junction temperature | 175 °C |
| Thermal resistance | RθJC max 1.4 °C/W; RθJA max 62 °C/W |

**Integration notes:** The threshold voltage is not the voltage needed for a fully enhanced power switch. The datasheet does not guarantee RDS(on) at a 3.3 V gate drive. Verify actual gate voltage, thermal design and safe operating area; the 47 A rating is not a free-air continuous rating. The metal tab is electrically connected to the drain; isolate it from grounded metal if required.

**Documentation:** [Infineon product page](https://www.infineon.com/part/IRLZ44N) · [Pinout and maximum ratings, p. 1](./Datasheet%20IRLZ44NPbF%20-%20infineon-irlz44npbf-datasheet-en.pdf#page=1) · [Electrical characteristics, p. 2](./Datasheet%20IRLZ44NPbF%20-%20infineon-irlz44npbf-datasheet-en.pdf#page=2) · [Safe operating area, p. 4](./Datasheet%20IRLZ44NPbF%20-%20infineon-irlz44npbf-datasheet-en.pdf#page=4) · [Thermal derating, p. 5](./Datasheet%20IRLZ44NPbF%20-%20infineon-irlz44npbf-datasheet-en.pdf#page=5).

---

## LM393

TI dual voltage comparator; reference for the bus-voltage threshold portion of the regenerative clamp. Values below apply to the standard **LM393** (non-B, non-A) unless stated.

| Specification | Value |
|---|---|
| Recommended supply | 2–30 V |
| Supply absolute maximum | 36 V |
| Output type | Open collector; requires external pull-up |
| Common-mode range | GND to VCC − 1.5 V at 25 °C; GND to VCC − 2 V over temperature |
| At 5 V supply | Conservative valid common-mode range 0–3 V |
| Input offset | 2 mV typical, 5 mV max at 25 °C; 9 mV max over temperature |
| Low output voltage | 0.13 V typical, 0.4 V max at 4 mA sink, 25 °C |
| Response time | 1.3 µs typical (test-condition dependent) |
| Operating temperature | 0–70 °C |

### 8-pin package (top view)

| Pin | Name | Pin | Name |
|---:|---|---:|---|
| 1 | 1OUT | 8 | VCC |
| 2 | 1IN− | 7 | 2OUT |
| 3 | 1IN+ | 6 | 2IN− |
| 4 | GND | 5 | 2IN+ |

**Integration notes:** When IN+ is below IN− the output sinks current; otherwise the output releases and the pull-up sets the high level. Do not connect the motor bus directly to a 5 V-powered comparator input; use the approved divider/reference circuit and keep thresholds within the valid input range. Verify hysteresis, gate pull-up and fail-safe behavior before powered tests. The LM393B has different ratings (2–36 V recommended supply and −40 to 85 °C); check the chip suffix instead of mixing specifications.

**Documentation:** [TI product page](https://www.ti.com/product/LM393) · [Pinout p. 3](./LM393B%2C%20LM2903B%2C%20LM193%2C%20LM293%2C%20LM393%20and%20LM2903%20Dual%20Comparators%20datasheet%20%28Rev.%20AH%29%20-%20lm393.pdf#page=3) · [Operating limits p. 4](./LM393B%2C%20LM2903B%2C%20LM193%2C%20LM293%2C%20LM393%20and%20LM2903%20Dual%20Comparators%20datasheet%20%28Rev.%20AH%29%20-%20lm393.pdf#page=4) · [Standard LM393 characteristics p. 8](./LM393B%2C%20LM2903B%2C%20LM193%2C%20LM293%2C%20LM393%20and%20LM2903%20Dual%20Comparators%20datasheet%20%28Rev.%20AH%29%20-%20lm393.pdf#page=8) · [Switching p. 10](./LM393B%2C%20LM2903B%2C%20LM193%2C%20LM293%2C%20LM393%20and%20LM2903%20Dual%20Comparators%20datasheet%20%28Rev.%20AH%29%20-%20lm393.pdf#page=10) · [Application circuits pp. 18–20](./LM393B%2C%20LM2903B%2C%20LM193%2C%20LM293%2C%20LM393%20and%20LM2903%20Dual%20Comparators%20datasheet%20%28Rev.%20AH%29%20-%20lm393.pdf#page=18).

---

## Adafruit LSM6DS3TR-C

Adafruit product 4503, 6-axis accelerometer and gyroscope breakout. Intended to record apparatus acceleration and rotation during gravity-dependent friction testing.

| Specification | Value |
|---|---|
| Breakout VIN | 3–5 V DC (use 3.3 V with Teensy) |
| Accelerometer full-scale options | ±2, ±4, ±8, ±16 g |
| Gyroscope full-scale options | ±125, ±250, ±500, ±1000, ±2000 °/s |
| Interfaces | I2C or SPI; STEMMA QT connectors |
| I2C address (7-bit) | 0x6A default; 0x6B with AD0 high / jumper closed |
| I2C pull-ups | 10 kΩ onboard per SDA/SCL (breakout level shifted) |
| ODR | Adafruit product page lists up to 1.6 kHz; consult ST chip ODR registers for mode-specific limits |
| Dimensions / mass | 25.3 × 17.8 × 4.6 mm / 1.7 g |

### Recommended preliminary I2C connection

| Breakout | Teensy 4.0 |
|---|---|
| VIN | 3.3 V |
| GND | GND |
| SDA | 18 (Wire SDA) |
| SCL | 19 (Wire SCL) |
| INT1 / INT2 | Optional digital inputs; configure only if needed |
| AD0 / D0 | Leave at default unless changing address |

Use 3.3 V on VIN to keep the breakout's host-side logic compatible with Teensy. Confirm actual firmware pin allocation. For SPI, SCL is SCK, SDA is MOSI, D0 is MISO and CS selects the device.

**Acquisition notes:** Select acceleration/gyro range and ODR based on test requirements, not advertised maximums. Log timestamps, configured ranges and sensor orientation; calibrate bias and scale. Accelerometer data represent specific force, not a direct measurement of gravitational acceleration independent of motion. The IMU's ODR is not necessarily the achievable timestamped logging rate.

**Documentation:** [Adafruit product specifications](https://www.adafruit.com/product/4503) · [Breakout pinout and wiring](https://learn.adafruit.com/adafruit-lsm6ds3tr-c-6-dof-accel-gyro-imu/pinouts) · [Arduino example](https://learn.adafruit.com/adafruit-lsm6ds3tr-c-6-dof-accel-gyro-imu/arduino) · [ST sensor datasheet](https://cdn-shop.adafruit.com/product-files/4503/4503_LSM6DS3TR-C_datasheet.pdf) · [Adafruit Arduino library](https://github.com/adafruit/Adafruit_LSM6DS).

---

## Integration quick reference

| Connection | Interface / level | Key consideration |
|---|---|---|
| Laptop ↔ Opal | Wi-Fi | Local SSH network |
| Opal ↔ Pi 5 | Gigabit Ethernet | Static Pi address |
| Pi 5 ↔ Teensy | USB Serial | Separate from Teensy hardware UART |
| Teensy ↔ RoboClaw | TTL packet serial (planned) | 3.3 V logic, crossed TX/RX and common ground |
| Motor ↔ RoboClaw | Brushed DC drive, nominal motor rating 24 V | Controller absolute bus limit 34 V; manage regeneration |
| Encoder ↔ RoboClaw | Quadrature A/B | Verify supply, count scale and direction |
| Teensy ↔ IMU | I2C, 3.3 V host logic | Default address 0x6A |
| Comparator / MOSFET / resistor | Regenerative clamp | Verify fitted parts, threshold, thermal sizing and power path against schematic |

**Bench status (25 Nov 2026):** Pi-to-Teensy compilation, firmware upload and bidirectional serial tested successfully; 10,000 PING transactions completed without invalid responses or timeouts, mean RTT 0.249 ms. This is a communication baseline, not a motor-on or full telemetry validation. Motor controller settings, encoder scale, final power distribution and clamp behavior require separate commissioning.

---

## Documentation notes

Keep this file and the six supplied PDFs together in `hardware_specs/` using their original filenames. Relative PDF links are encoded for spaces and parentheses. Page links may open at the beginning of a PDF on GitHub; the listed page numbers remain the reference.

| File / discrepancy | Action |
|---|---|
| [GL-SFT1200 datasheet](./sft1200_datasheet_20240301%281%29.pdf) | Opal; corrected local router reference. |
| [Pittman datasheet](./Ametek_Pittman_9236S009%281%29.pdf) | PDF says 9236S009-R1-SP; reseller listing says 9236S009-SP and differs slightly in speed/peak torque. Verify actual label. |
| [RoboClaw model datasheet](./roboclaw_datasheet_2x7A%281%29.pdf) | Version 3.0; use for model-specific pinouts and electrical limits. |
| [RoboClaw user manual](./roboclaw_user_manual%281%29.pdf) | Revision 6.0, firmware 4.3.0 and newer; check firmware support for commands. |
| [IRLZ44NPbF datasheet](./Datasheet%20IRLZ44NPbF%20-%20infineon-irlz44npbf-datasheet-en.pdf) | Rev. 2.1; confirm IRLZ44N vs earlier IRLZ34N prototype. |
| [LM393 family datasheet](./LM393B%2C%20LM2903B%2C%20LM193%2C%20LM293%2C%20LM393%20and%20LM2903%20Dual%20Comparators%20datasheet%20%28Rev.%20AH%29%20-%20lm393.pdf) | TI SLCS005AH, April 2025; use tables for actual part suffix. |

The Pi 5, Teensy and IMU references are online because no corresponding PDFs were supplied with this request. The guide covers the requested hardware plus the Pi 5; it is not a full BOM. Final battery, regulator, fuse, temperature sensing and other circuit-component specifications should be added when their exact installed part numbers and documentation are confirmed.
