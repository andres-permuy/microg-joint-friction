# Historical motor telemetry audit — Phase 4B–4C

Date: 2026-12-09. Sources: four CSVs supplied in `microg_motor_data.zip`, retained under `legacy_code/roboclaw-motor-testing/data/`; source code in the supplied dev snapshot; Pittman reference model in `sources/motor_model_reference.md`. These recordings predate the modular experiment software. No motion is authorized by this report.

## Reproducible selection rules

- Duty check: select `phase == DRIVE`, group by `duty_percent`, select rows with `time_s >= max(time_s) - 1` within each group. All eight windows contain 19 rows.
- V5: select `phase == DRIVE` and `time_s >= 20` (ends at 30.000367 s). For reported current statistics, retain only `fresh_safety == 1`. Report arithmetic sample means and sample standard deviations (N−1), retaining zero and negative values. Fresh means a host read, not an independent internal measurement.
- V6.1 and V8: select `phase == DRIVE`, group by `stage_id`, retain `current_fresh == 1` for current statistics. All selected rows are marked fresh. These are 0.5 s startup tests, not steady-state plateaus.
- Nominal moving friction model for positive speed n: `(0.00564924 + 3.57394e-6 * n * pi / 30) / 0.04582946` A. This is a reference prediction, not a current calibration.

## Recordings

| File | Rows |
|---|---:|
| duty_check_20261208_185632_012487.csv | 841 |
| motor_velocity_v5_20261208_191458_192781.csv | 3439 |
| motor_velocity_v6_1_20261208_194316_706237.csv | 4963 |
| motor_velocity_v8_20261208_201125_922186.csv | 2006 |
| Total | 11249 |

## V5 sustained 10% duty plateau

1001 telemetry rows, 167 newly requested current samples. Controller speed mean 492.0821 RPM (SD 0.4035), encoder-difference RPM mean 491.6842 (SD 40.0219), rolling RPM mean 491.9148. Aggregate encoder displacement 163970 counts over 10.000006 s using recorded host row times and provisional 2000 counts/rev: 491.9097 RPM. This verifies internal agreement, not mechanical encoder calibration.

Current mean (fresh only) −0.026407 A (SD 0.058188), min −0.32 A, max +0.06 A, median 0 A, 85/167 zero (50.90%), 68/167 negative and 14/167 positive. Mean using all rows including cached values −0.026474 A. Median interval between electrical read timestamps 60.003 ms. Nominal reference current at the observed speed ~0.1273 A. Neither sign inversion nor removal of cached rows reconciles this result with the nominal model.

## Duty sweep, final 1 s per segment

| Duty % | Mean RPM | RPM SD | Mean reported A | Zero fraction % | Nominal A |
|---:|---:|---:|---:|---:|---:|
| 5 | 222.845 | 0.316 | −0.02684 | 63.16 | 0.12509 |
| 10 | 488.945 | 0.239 | −0.06421 | 31.58 | 0.12726 |
| 20 | 998.037 | 0.988 | −0.01105 | 73.68 | 0.13142 |
| 35 | 1766.026 | 2.067 | −0.01947 | 36.84 | 0.13769 |
| 45 | 2276.368 | 0.903 | +0.00895 | 47.37 | 0.14186 |
| 65 | 3299.373 | 0.711 | −0.00842 | 63.16 | 0.15021 |
| 75 | 3802.044 | 0.630 | −0.01947 | 63.16 | 0.15432 |
| 85 | 4291.601 | 0.498 | +0.00842 | 31.58 | 0.15831 |

Last RELEASE sample: time 45.906940 s, command 0%, reported PWM 8327, RPM 1796.19, current −0.38 A. Stop not verified by the end of the recording. Feedforward map is historical, not a safe speed envelope.

## V6.1 vs V8 startup comparison

| Version | Stage | N | Mean RPM | Max RPM | Mean PWM raw | Mean current A | Current SD A | Zero % |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| V6.1 | 1 | 51 | 14.642 | 33.00 | 584.73 | −0.044510 | 0.072590 | 43.14 |
| V6.1 | 2 | 51 | 10.312 | 27.45 | 588.53 | −0.046863 | 0.071735 | 37.25 |
| V6.1 | 3 | 50 | 10.041 | 23.91 | 591.60 | −0.048200 | 0.066477 | 42.00 |
| V8 | 1 | 51 | 12.650 | 28.14 | 588.96 | −0.649804 | 0.017719 | 0 |
| V8 | 2 | 51 | 9.235 | 21.93 | 588.53 | −0.653922 | 0.017672 | 0 |
| V8 | 3 | 51 | 15.823 | 36.78 | 592.41 | −0.657059 | 0.018793 | 0 |

Pooled drive sample means: V6.1 −0.046513 A (152 samples); V8 −0.653595 A (153 samples); difference −0.607082 A. Both have ~10 ms median current read spacing and 2% commanded duty. Both report exactly zero current in READY and COAST. V8 `plateau_stable` never asserted. Encoder displacements remain positive during all six startup segments. Source inspection shows both scripts use `c.read(c.r.ReadCurrents)[0]/100`; no explicit scaling difference. Historical physical configuration, wiring, load and measurement state cannot be fully reconstructed from CSVs. The discrepancy is real in the logged data but its cause is not established.

## Interpretation and follow-up

- Speed conversion is provisionally supported for positive rotation; physical CPR and reverse direction remain unverified. SDK `_read` dispatches `long` to `_readlong` and `slong` to `_readslong`; verify the actual helper implementation and command 18 representation before applying any signed conversion. Manual p. 71 distinguishes encoder status bits from speed direction status.
- Current is not calibrated. Do not flip its sign, discard zeros, subtract an arbitrary offset, use absolute current, or fit torque/friction to these historical data.
- BasicMicro manual revision 6.0 pp. 11, 74 describes PWM-on-time current sampling, about 50 ms averaging and 10 mA reporting increments. Host reads at 100 Hz are not independent 100 Hz current measurements. Manual: https://downloads.basicmicro.com/docs/roboclaw_user_manual.pdf
- Independently measure signed mean armature current with suitable bidirectional PWM-capable instrumentation; compare time-aligned measurements at qualified steady points in both directions. Battery current is not armature current. Verify controller settings and repeatability before deriving a correction. A controller-only alternate status register is a consistency check, not an independent measurement.
- If no current reference is available, consider coastdown characterization after verifying true electrically passive coast, adequate guarding, stopping behavior, and combined inertia. `-J_total * d(omega)/dt` estimates lumped loss torque only when electromagnetic/external shaft torque is negligible. If inertia is unknown, report deceleration comparisons, not calibrated torque. Do not claim static breakaway friction from coastdown.
- Powered tests remain gated by mechanical guard, flywheel/hub qualification, regeneration clamp, independent stop/isolation and approved operating limits. Do not change limits or use historic high-speed trials as qualification. Keep the software motion gate false until these are resolved.
