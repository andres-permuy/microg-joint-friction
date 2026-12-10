# Per-pass results

Each archived pass has a folder under `ground/` or `reduced-g/`. The name includes the slot and a digest of the input and analysis version. Replaying the same pass verifies and reuses its result. Historical ground captures without flight slots are labeled separately.

Open **model.svg** to see the measured encoder trajectory, residuals and loss versus speed. **model.json** contains the Coulomb–viscous and moving Stribeck coefficients, the fit preference, any interpretation flags or exclusion reason. A numerical Stribeck fit can be weakly identified. The moving low-speed limit is distinct from static breakaway. Torque values are conditional on the provisional assembly inertia.

The full combined sensor CSV, capture manifest, window bounds and SHA-256 checksums accompany each result. Eligible fits also include `positions.csv`, `derivatives.csv` and `curve.csv`. The source recorder retains its complete transaction journal under the selected recordings directory. Faulted or ineligible attempts receive a status record; plots require an eligible fit.

## Final ground figure

The pooled figure includes all 14 eligible ground releases, including the earlier 0° rehearsal and backup 13. Fourteen distinct input recordings contribute across 0° (4), 30° (3), 60° (4) and 90° (3). Each chart compares two fits to the same encoder positions. Over the shared measured speed bands, the nonlinear fit reduced mean held-out loss error only at 0°. The 90° nonlinear fit reached the zero bound on its Coulomb term. The JSON contains the fold-level scores and parameter flags. [Stribeck model](ground/Stribeck_Model.svg) · [Fit report](ground/Stribeck_Model.json) · [How to regenerate](../README.md#final-stribeck-figure)

## Ground verification

On December 10, 2026 the rig completed three nominal 500 RPM ground releases at each latch. Backup 13 repeated pass 12 at 60°. Measured plateaus ranged from 481.4 to 495.6 RPM. Every pass verified standstill within its 20 s window, 13.82–16.46 s after START. The stationary IMU check matched every selected latch within 2°. Per-pass median motor-surface temperatures ranged from 28.61 to 28.79 °C. Temperature is recorded as an experimental condition. These rehearsals did not vary it independently.

The CSV link opens the full combined acquisition, while each fit uses only the contiguous in-window coast (3.88–4.33 s). Both models returned coefficients on all 13 passes. Four passes favored the moving Stribeck fit. On the other nine, the nonlinear fit improved little, the measurements did not bracket the transition, or the optimizer reported a boundary or convergence issue. The model JSON records the reason for each pass.

| Pass | Latch | Plateau (RPM) | Eligible coast (s) | Fit screening | Files |
|---|---:|---:|---:|---|---|
| 01 | 0° | 486.3 | 4.02 | Stribeck favored | [CSV](ground/pass_01_6d0ceb8bcd3e3cf6/combined.csv) · [Model](ground/pass_01_6d0ceb8bcd3e3cf6/model.json) · [Plot](ground/pass_01_6d0ceb8bcd3e3cf6/model.svg) |
| 02 | 0° | 487.7 | 4.11 | Stribeck unresolved | [CSV](ground/pass_02_9455ba91cdb5f8b1/combined.csv) · [Model](ground/pass_02_9455ba91cdb5f8b1/model.json) · [Plot](ground/pass_02_9455ba91cdb5f8b1/model.svg) |
| 03 | 0° | 486.9 | 4.04 | Stribeck unresolved | [CSV](ground/pass_03_95d7c4953ea72756/combined.csv) · [Model](ground/pass_03_95d7c4953ea72756/model.json) · [Plot](ground/pass_03_95d7c4953ea72756/model.svg) |
| 04 | 90° | 492.9 | 4.18 | Stribeck favored | [CSV](ground/pass_04_3d8b43df36027518/combined.csv) · [Model](ground/pass_04_3d8b43df36027518/model.json) · [Plot](ground/pass_04_3d8b43df36027518/model.svg) |
| 05 | 90° | 494.2 | 4.14 | Stribeck favored | [CSV](ground/pass_05_3568c05b810c14a5/combined.csv) · [Model](ground/pass_05_3568c05b810c14a5/model.json) · [Plot](ground/pass_05_3568c05b810c14a5/model.svg) |
| 06 | 90° | 495.6 | 4.33 | Stribeck unresolved | [CSV](ground/pass_06_375bfc4261006b3d/combined.csv) · [Model](ground/pass_06_375bfc4261006b3d/model.json) · [Plot](ground/pass_06_375bfc4261006b3d/model.svg) |
| 07 | 30° | 481.4 | 3.98 | Stribeck unresolved | [CSV](ground/pass_07_5c579220705036dd/combined.csv) · [Model](ground/pass_07_5c579220705036dd/model.json) · [Plot](ground/pass_07_5c579220705036dd/model.svg) |
| 08 | 30° | 481.6 | 3.95 | Stribeck unresolved | [CSV](ground/pass_08_a3245adaa7c0310a/combined.csv) · [Model](ground/pass_08_a3245adaa7c0310a/model.json) · [Plot](ground/pass_08_a3245adaa7c0310a/model.svg) |
| 09 | 30° | 482.9 | 3.88 | Stribeck unresolved | [CSV](ground/pass_09_6add358c8b72b660/combined.csv) · [Model](ground/pass_09_6add358c8b72b660/model.json) · [Plot](ground/pass_09_6add358c8b72b660/model.svg) |
| 10 | 60° | 487.3 | 3.95 | Stribeck unresolved | [CSV](ground/pass_10_78048ba9b296baa4/combined.csv) · [Model](ground/pass_10_78048ba9b296baa4/model.json) · [Plot](ground/pass_10_78048ba9b296baa4/model.svg) |
| 11 | 60° | 487.0 | 4.12 | Stribeck unresolved | [CSV](ground/pass_11_cc9ce30eddc9038e/combined.csv) · [Model](ground/pass_11_cc9ce30eddc9038e/model.json) · [Plot](ground/pass_11_cc9ce30eddc9038e/model.svg) |
| 12 | 60° | 489.1 | 4.01 | Stribeck favored | [CSV](ground/pass_12_60832a6c25e91847/combined.csv) · [Model](ground/pass_12_60832a6c25e91847/model.json) · [Plot](ground/pass_12_60832a6c25e91847/model.svg) |
| 13 (repeat of 12) | 60° | 490.5 | 4.05 | Stribeck unresolved | [CSV](ground/pass_13_b48fba73124de70c/combined.csv) · [Model](ground/pass_13_b48fba73124de70c/model.json) · [Plot](ground/pass_13_b48fba73124de70c/model.svg) |

The first attempt at pass 11 reached the 60 s START timeout. Its 6,035 samples recorded zero PWM, zero encoder travel and zero reported RPM. The recorder closed before the science window opened. The pass 11 row above uses the separately authorized ground attempt. [Timeout record](ground/pass_11_e9b5e26f76ea8e9b/model.json) · [Recorded samples](ground/pass_11_e9b5e26f76ea8e9b/combined.csv)

An earlier 0° ground rehearsal is also available for comparison. Its files were generated by replaying the original recording through the same analysis. [Earlier pass 1 model](ground/pass_01_433e024a3683933d/model.json) · [Plot](ground/pass_01_433e024a3683933d/model.svg)

## Encoder breakaway screens

The table lists completed ground ramps with recorder-verified standstill. The 60° pilot used coarser steps. Each circle on the final figure is one fine ramp. PWM is the applied duty sampled at the first count of a confirmed forward departure. The confirmation required three consecutive samples above rest and at least two counts of net movement. [Combined figure](ground/Stribeck_Model.svg) · [Source inventory and step schedules](ground/Stribeck_Model.json)

| Slot | Fixture | Ramp | First count, applied PWM (%) | Confirmation, applied PWM (%) | Time between endpoints (ms) | Files |
|---|---:|---|---:|---:|---:|---|
| 17 | 0° | fine | 0.201 | 0.250 | 520 | [CSV](ground/pass_17_e8a5e89c6223d169/combined.csv) · [Onset](ground/pass_17_e8a5e89c6223d169/window.json) |
| 18 (repeat 14) | 60° | fine | 0.250 | 0.250 | 60 | [CSV](ground/pass_18_ad31d59d0eca9460/combined.csv) · [Onset](ground/pass_18_ad31d59d0eca9460/window.json) |
| 20 (repeat 16) | 90° | fine | 0.150 | 0.501 | 1440 | [CSV](ground/pass_20_1f2dda71cee59332/combined.csv) · [Onset](ground/pass_20_1f2dda71cee59332/window.json) |
| 14 | 60° | coarse | 0.250 | 0.250 | 30 | [CSV](ground/pass_14_91c86dc054356cd4/combined.csv) · [Onset](ground/pass_14_91c86dc054356cd4/window.json) |

The endpoints are the applied PWM at the first forward count in a persistent excursion and at its confirmation. In the 90° run they were 1.44 s apart. They describe two observations during a stepped ramp, rather than a calibrated threshold interval. The records describe onset at the encoder resolution and dwell used here. The signed RoboClaw current is retained as telemetry. Absolute breakaway torque and repeat variability under the fine schedule remain unresolved.

Slot 15 was excluded. Capture fault: Fault: Start cancelled or unrecognized cue; final idle = False. All 408 samples showed zero PWM, zero encoder displacement and zero reported RPM. The command journal recorded no motor command. [Raw manifest](ground/pass_15_a8caf9b4427951dd/manifest.json) · [Samples](ground/pass_15_a8caf9b4427951dd/combined.csv)

Slot 16 was excluded. Capture fault: Fault: Stationary IMU fixture orientation does not match operator label; final idle = False. Preflight measured 30.60° while the selected latch was 90°. The command journal recorded no motor command. [Raw manifest](ground/pass_16_afd8aa2e8f200629/manifest.json) · [Samples](ground/pass_16_afd8aa2e8f200629/combined.csv)

Slot 19 was excluded. Capture fault: Fault: unexpected reversal; final idle = False. The encoder confirmed forward onset with 316/32767 applied PWM (0.964%) before release. Five reverse counts during the zero-command idle dwell triggered the reversal guard. Emergency zero was acknowledged; the operator subsequently confirmed physical standstill. [Raw manifest](ground/pass_19_9698a22359da6276/manifest.json) · [Samples](ground/pass_19_9698a22359da6276/combined.csv)
