# Coastdown experiment — agreed procedure and implementation baseline

**Date:** 2026-12-09  
**Branch:** `stribeck_testing`  
**Status:** agreed experiment design; powered release and operating envelope not yet qualified.  
**Purpose:** freeze the scientific procedure and the controller assumptions before Phases 5–10. Changes to this procedure should be recorded explicitly in this document and in run metadata, rather than silently changing experimental definitions in code.

## 1. Scientific objective and measurement hierarchy

Characterize how gravitational loading orientation affects the lumped rotational losses of the Pittman motor and attached flywheel. The four mechanical latch positions are 0° (shaft upward), 30°, 60°, and 90° (shaft horizontal). This is a terrestrial orientation-dependent experiment, not a measurement in actual microgravity. Motor brushes, bearings, windage, mounting effects and residual electromagnetic torque may contribute to the losses.

- **Primary:** electrically passive coastdown, measuring encoder-derived deceleration as a function of speed. Before inertia is established, report deceleration in rad/s² or torque divided by inertia; do not report absolute measured torque.
- **Complementary:** steady-speed armature current and torque estimates, contingent on validating current measurement sign, accuracy and interpretation.
- **Optional:** dedicated slow breakaway test for static friction, contingent on current calibration, mechanical safety, and a qualified control procedure. The moving-friction Stribeck limit is not a direct measurement of static breakaway torque.
- Preserve acceleration, steady-state and release observations as well as the accepted coastdown data. Do not discard the current channel, but do not treat unvalidated RoboClaw current as measured torque.

## 2. Frozen trial sequence

| Stage | Operation | Scientific purpose / acceptance condition |
|---|---|---|
| 1. Initialize | Check firmware, expected settings, controller status, IMU, temperature, guard, and qualified operating envelope. Confirm requested latch and acquire stationary reference data. | Repeatable initial conditions. No motion if preflight fails. |
| 2. Breakaway | Optional controlled ramp from rest, only after separate qualification and current validation. | Identify static breakaway torque; omit or label unvalidated if prerequisites are absent. |
| 3. Accelerate | Use bounded motor commands to reach an approved initial speed. | Record the actual velocity trajectory and current. |
| 4. Stabilize | Hold target speed and evaluate steady-state acceptance. | Establish a repeatable starting velocity, low acceleration and stable orientation. |
| 5. Measure | Record accepted steady-state window, preserving current, speed, temperature, and orientation. | Complementary torque estimate if armature current is validated. |
| 6. Release | Request zero drive using the qualified release procedure; record request, acknowledgement, actual PWM and status. | Identify the release transient; zero command alone does not establish coast. |
| 7. Coastdown | After qualified freewheel conditions are satisfied, record until stationary; preserve pre-coast data separately. | Primary moving-loss characterization across the observed velocity range. |
| 8. Analyze | Reconstruct signed encoder trajectory, compare velocity estimates, fit friction models and assess residuals/uncertainty. | Quantify losses; distinguish nominal predictions from measured quantities. |
| 9. Repeat | Reproduce approved trials at each latch and comparable initial speed and temperature. Reorient only after verified standstill and motor isolation. | Estimate repeatability and orientation dependence. |

The release transient, coastdown and stationary confirmation are distinct states. Any operational state can transition to a fault/abort path that preserves data and follows the qualified stopping procedure. A timeout or failed read is not evidence of standstill. Do not automatically rearm after a fault. Operator controls, exact speed targets, plateau durations, repetitions, stop thresholds and timeout values are not yet finalized and must be stored in validated YAML once qualified.

## 3. RoboClaw idle/freewheel configuration

Verified project baseline: RoboClaw 2x7A, firmware `USB Roboclaw 2x7A v4.4.9`, BasicMicro Python SDK 2.0.10, M1, packet address 128, USB CDC. Existing controller limits and interlocks remain in force. This document does not authorize changing them.

Previously successful `GetPWMIdle(128)` response:

```text
(True, 0.0, False, 1.0, False)
```

The installed SDK decodes each mode/delay byte using `(byte & 0x7F) / 10` for seconds and `bool(byte & 0x80)` for mode. BasicMicro's user manual, rev. 6.0, pp. 89–90, commands 160/161, defines clear mode bit as freewheel and set bit as braking. The delay is applied after actual PWM reaches zero, not merely after a host command is sent.

| Channel | Idle delay | Braking mode | Intended behavior |
|---|---:|---|---|
| M1 (active) | 0.0 s | False | Freewheel with no configured delay after PWM reaches zero |
| M2 (unused) | 1.0 s | False | Freewheel after delay |

This confirms the **configured** behavior, not the actual absence of winding current or electromagnetic braking. The `M1 idle` status, zero reported PWM and zero reported current are useful necessary observations but do not independently establish passive electrical behavior. Before accepting coastdown as mechanical loss, verify release at a mechanically qualified low-energy condition and, where practical, use suitable independent armature-current/electrical measurements or a safely engineered open-circuit comparison. Do not open or rewire energized motor leads. The historical 85% duty test ended during RELEASE at a reported 1796 RPM and nonzero reported PWM, so that release must not be treated as an accepted passive coast.

Implementation state sequence:

```text
DRIVE / SETTLE / MEASURE
  -> RELEASE_REQUESTED
  -> RELEASE_TRANSIENT
  -> FREEWHEEL_CONFIRMED (operational criteria, previously qualified electrically)
  -> COASTDOWN
  -> STATIONARY_CONFIRMED
  -> COMPLETE / NEXT TRIAL
```

Log both host request and acknowledgement timestamps, actual PWM, encoder and speed, current, bus voltage and status. Exclude release transients from passive fit. Verify stationary using encoder displacement and velocity over a configurable observation window, not an idle bit alone. Retain independent hardware disarm, guarding, qualified safe stopping, regenerative clamp and voltage monitoring. The current measurement uncertainty does not justify disabling current guards.

### 2026-12-09 optional PWM drive-mode readback

`ReadPWMMode()` (command 149 / 0x95) timed out after two SDK attempts; the exception terminated the diagnostic before later reads. This command reads inductive/resistive drive mode, not idle behavior. The manual describes a two-byte response, consistent with the SDK source shown by the operator. Cause is unconfirmed; it could be a command-specific firmware/interface issue or a transient connection failure. Recheck established read-only commands first. Do not update firmware, write settings or make command 149 a mandatory preflight dependency on this evidence. If repeatably unavailable, record it as unavailable and verify the drive mode through Motion Studio when practical. The current idle-mode baseline is independently established by prior successful readbacks.

`GetStatus()` (command 73) exists in SDK but has not been live-validated. Its field labels for speed differ from the manual's packet description; do not integrate it as a replacement for validated individual reads until layout, signed fields, timing and live consistency are verified.

## 4. Model and fitting strategy

Use signed angular velocity omega (rad/s), angular acceleration alpha (rad/s²), total rotating inertia J (kg m²), and calibrated signed mean armature current I (A).

```text
J alpha = Kt I - tau_loss - tau_external

Steady speed: tau_loss ≈ Kt I          (negligible external torque)
Passive coast: tau_loss ≈ -J alpha   (negligible electromagnetic/external torque)
```

Nominal motor reference (Pittman datasheet, p. 1): Kt = 0.04583 N m/A; Ke ≈ 0.04584 V s/rad; Coulomb torque = 0.00564924 N m; viscous coefficient ≈ 3.574e-6 N m s/rad; rotor inertia = 7.06155e-6 kg m²; R = 2.49 ohm; L = 2.6 mH. See `motor_model_reference.md` for provenance and conversions. The manufacturer does not supply static friction, Stribeck velocity or exponent. Use its coefficients as reference values and initial guesses, not exact constraints on the assembled apparatus.

Moving Coulomb-plus-viscous model (omega != 0):

```text
tau_loss(omega) = Tc sign(omega) + b omega
```

Candidate Stribeck extension:

```text
tau_loss(omega) = [Tc + (Ts - Tc) exp(-(abs(omega)/omega_s)^p)] sign(omega) + b omega
J d(omega)/dt = -tau_loss(omega)      # passive coast
```

Fit the simplest identifiable model first; compare with the Stribeck extension only if low-speed coverage, noise and repeatability justify additional parameters. Treat Ts as the moving model's extrapolated low-speed torque, not an independently measured static threshold. Consider unmodeled windage and other losses when interpreting residuals; any added drag term must be justified by data. Compare models using held-out runs and residuals, not goodness of fit alone.

Analysis paths:

1. Unwrap the encoder counts, retain actual host acquisition times, convert using the provisional 2000 counts/rev until physical CPR is verified, and compare filtered/direct speed and instantaneous speed with encoder displacement. Use a consistent velocity interval and exclude direction ambiguity, resets, release transients and the terminal stationary region.
2. Estimate alpha using local trajectory fits or appropriate smoothing; report sensitivity to window length and measurement resolution. Compute -alpha before inertia is available and -J alpha when justified.
3. Fit the coastdown trajectory by integrating the ODE and comparing predicted velocity or encoder position with measurements. Stop at the zero-velocity event rather than integrating through rest with a moving-friction law. Compare with derivative-based results. Encoder position fitting can avoid differentiating noisy speed data twice.
4. Before J is known, only ratios Tc/J, b/J, Ts/J etc. are identifiable from passive coastdown. Do not fix manufacturer Tc or b to infer J and then claim independent friction identification. Relative deceleration comparisons at matched speed remain useful with the same rotating assembly.
5. Compare orientations at overlapping measured velocity ranges, with comparable thermal conditions and repeated trials. Report uncertainty from inertia, encoder scale, fitting, electrical release and temperature. Do not interpret the residual from nominal motor friction as isolated bearing friction.

## 5. Flywheel inertia — pending physical information

Operator-supplied description (2026-12-09): two stacked acrylic disks, upper radius 129.60 mm (0.12960 m), lower radius 139.56 mm (0.13956 m), joined to a metal shaft clamp with four metric bolts and four lock washers. Photos show the assembly and central fasteners. The exact clamp, rotating fastener geometry, disk thicknesses, masses and holes are unverified. Confirm the supplied dimensions are radii, not diameters, against the CAD/BOM. Do not infer mass or thickness from image perspective. Do not include stationary motor-mount bolts or plate in the rotating inertia.

For uniform solid disks of mass m in kg, the nominal contributions would be:

```text
J_upper = 0.5 m_upper (0.12960)^2 = 0.00839808 m_upper
J_lower = 0.5 m_lower (0.13956)^2 = 0.0097384968 m_lower
```

For annular disks use `0.5 m (R_outer² + R_inner²)`; account for other holes/cutouts via CAD mass properties or geometric subtraction. For fasteners use their own centroidal inertia plus `m r²`. Determine the clamp and all actually rotating hardware inertia about the same shaft axis. Use measured assembly geometry or CAD with correct materials and mass properties; do not double-count fasteners included in CAD. Total inertia is `J_rotor + J_external_assembly`. The existing configuration key `motor.flywheel_inertia_kg_m2` should denote the entire external rotating assembly, excluding motor rotor, when populated; document that convention alongside provenance.

Keep `config/calibration.yaml` unchanged for now:

```yaml
motor:
  flywheel_inertia_kg_m2: null
```

No verified numeric placeholder is possible with the supplied geometry alone. Any later simulation-only numerical estimate must be separately labeled with assumptions, not used as calibration or to authorize operating speeds. A powered coastdown trial still requires a qualified mechanical/energy envelope, independent of whether absolute inertia has been finalized. The current guard `allow_motor_motion: false` remains unchanged until the later qualification phase.

Request from mechanical lead: CAD mass properties about the motor shaft (or disk masses and thicknesses, hole dimensions, clamp mass/geometry, bolt/washer masses and bolt-circle radius), material grades, assembly mass and uncertainty, and the mechanically approved speed/guarding limits. No immediate disassembly is required for software development.

## 6. Acquisition and experiment metadata

Use existing modular interfaces. Initial host target: 100 Hz encoder/motor and IMU polling, 10 Hz temperature logging. Preserve raw encoder and speed words/status, instantaneous speed when validated, raw signed current and PWM, bus voltage, status, host transaction timestamps, Teensy sequence/device timestamps and IMU/ADC readings. Actual sensor update rates are not necessarily host polling rates. Record release boundaries and stop/abort events. Report missing slots, communication failures and data coverage; do not interpolate gaps silently.

Record fixture nominal latch, continuous session-relative IMU angle, original raw acceleration and gyro, starting and ending estimated casing temperature, session zero reference, direction, initial/actual speed, calibration/config snapshots, software commit, inertia provenance and qualification record. Absolute shaft-to-gravity alignment remains independently unverified. Keep the base fixed across each sequence; if moved, reacquire session reference and record it. Maintain thermistor mounting/contact consistently.

## 7. Open gates and next work

- Read-only command 149 troubleshooting, re-confirm idle mode, baseline and optional instantaneous speed.
- Physical encoder CPR/direction verification and independent speed comparison where practical.
- Qualify flywheel mechanical integrity, guarding and allowed energy/speed, bus/clamp transients, release/stop and loss-of-communication handling. Nominal motor ratings and historical high speeds are not authorization.
- Validate true passive coast, preferably with independent electrical evidence. Report apparent total loss if residual braking cannot be excluded.
- Obtain external rotating inertia and uncertainty; otherwise report normalized loss only.
- Current accuracy remains unresolved; preserve raw readings and investigate the INA238 only if useful and appropriately qualified for the measurement location. DC bus current is not winding current. Do not install a DC monitor directly in PWM motor leads without electrical suitability and transient validation.
- Implement and validate safe motor control, plateau, coastdown, integration, analysis and automation in the existing phased development order. No new firmware or wiring change is authorized by this reference.

## References

- `motor_model_reference.md` — nominal motor model, instrument limits.
- `historical_motor_analysis.md` — V5/V6.1/V8 and duty data, current discrepancy and release finding.
- `hardware_specs/Ametek_Pittman_9236S009.pdf`, p. 1.
- BasicMicro RoboClaw Series User Manual, rev. 6.0, commands 18/30, 49, 73, 90, 148/149, 160/161: https://downloads.basicmicro.com/docs/roboclaw_user_manual.pdf (especially pp. 89–90 for PWM and idle modes).
- BasicMicro Motion Studio General Settings: https://resources.basicmicro.com/manual/roboclaw/motion-studio-general-settings/
- Operator terminal readbacks and flywheel description/photos, 2026-12-09; exact CAD and physical inertia pending.
