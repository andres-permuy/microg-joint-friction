# Microgravity joint friction experiment — development and ground-test handoff

**Checkpoint · December 10, 2026 · Acrylic flywheel · Ground data only**

We began with a rig that reached 1,000 RPM reliably and then stopped recording on an electrical guard during release. We traced the stop to the controller’s duty ramp, demonstrated a faster documented release on the bench supply, completed a 24-trial orientation study, and built and physically rehearsed the numbered parabola experiments. The acrylic data now support a modest orientation effect during coast and a separate measurement of the onset of forward motion. Absolute mechanical friction, static breakaway torque, and the response to reduced gravity remain open measurements.

[Final ground figure](model_results/ground/Stribeck_Model.svg) · [Numerical fit and input inventory](model_results/ground/Stribeck_Model.json) · [Per-pass data and exclusions](model_results/README.md) · [Operator README](README.md)

## 1. The question and the two branches

Does changing the load on a rotary joint change its friction as a function of speed? On Earth, 0° means the shaft points vertically upward and 90° means it is horizontal. The four latches redistribute the flywheel’s weight between axial and radial bearing loads while the apparatus remains at 1 g. Our flight hypothesis is that the curves at different angles will draw closer together as the weight-induced part of those loads decreases. We also wanted to learn whether breakaway and low-speed losses were especially sensitive to that change. [Original science question and hypotheses](https://github.com/andres-permuy/microg-joint-friction/blob/26887be/sources/ai_handoff_doc/microgravity_experiment_design_project_summary%281%29.md#7-formalized-science-question-and-hypothesis)

| Checkout | What the next operator will find |
|---|---|
| `stribeck_testing` at `26887be` | Development history, manufacturer PDFs, release fault evidence, pilot and matched-campaign recordings, held-out comparisons, ground characterization tools. Pi path `/home/stribeck/microg_project/microg-joint-friction`. [Research branch at the checkpoint](https://github.com/andres-permuy/microg-joint-friction/tree/26887be) |
| `parabola-experiments` at `0d31522` | Standalone setup, one operator entry point, 20 numbered slots, per-pass and pooled analysis, committed ground data and figure. Pi path `/home/stribeck/microg_project/microg-parabola`. This is the feature branch for team review before integration with the default branch. [Experiment branch at the checkpoint](https://github.com/andres-permuy/microg-joint-friction/tree/0d31522) |

The original laptop snapshot contains `Microgravity_Experiment_Final_Development_Handoff_2026-12-09.md` and `Microgravity_Codex_Astra_Launch_Prompt.md`. They describe the inherited state and priorities. For the subsequent work, use the December 10 recordings, readbacks and reports. Manufacturer documents establish nominal part behavior and ratings. Installed configuration and timestamped data establish what this bench actually did.

## 2. Apparatus and starting point

- **Drive and power.** Pittman 9236S009 brushed DC motor on M1 of a USB RoboClaw 2x7A, firmware 4.4.9. We used the 9236S009-R1-SP product sheet as the motor reference. The original DeWalt 20 V MAX battery was replaced by a 20 V adjustable Kungber supply feeding the boost stage. The matched trials sampled 24.1–24.3 V at the controller. The exact supply current limit and its ability to absorb returned energy are unverified. The reachable positive-feed switch disconnects the RoboClaw and S5-controlled clamp while the upstream buck keeps the Pi and router powered. The installed clamp uses a 10 Ω, 100 W resistor. Historical schematics differ on the MOSFET and gate interface. S5 configuration was read back, but no scope or independent measurement established the bus peak, clamp current or switching threshold. [Electrical findings and readbacks](https://github.com/andres-permuy/microg-joint-friction/blob/26887be/results/release_review_20261210/findings.md#controller-clamp-and-supply)
- **Position, orientation and temperature.** The E30B encoder is specified at 500 cycles/revolution. We decode nominally at 2,000 counts/revolution, or 0.18°/count. The Teensy 4.0 streams the frame-mounted LSM6DS3TR-C IMU at a nominal 104 Hz sensor rate and reads the motor-surface NTC on A0. The stationary 1 g reference verifies latch orientation. The thermistor records surface temperature, with thermal paste from Campaign B onward. Neither winding temperature nor an independent count-per-turn calibration was measured. [Hardware configuration](config/hardware.yaml) · [Calibration](config/calibration.yaml)
- **Inherited software.** The initial repo already had the sensor interfaces, host-timestamped motor and sensor acquisition, signed speed decoding, plateau estimation, coast selection, offline fitting and resumable research campaigns. Motor and sensor reads have separate timestamps. Earlier work had corrected a disconnected encoder, unsigned reverse-speed decoding and nuisance stops during terminal settling. The one-second encoder-displacement estimator qualified the last two original 1,000 RPM plateaus. We retained it and investigated what happened *after* release.

| Earlier campaign | Evidence carried into this session |
|---|---|
| A | 12 completed nominal 120 RPM trials, three per angle, before the thermistor attachment changed. |
| B | 37 of 52 planned trials. All 20 reference-120 and 12 plateau-3% runs completed, plus five long-190 runs at 0°. Fifteen long-190 trials at the other angles remained deferred after speed-guard events. Three vertical long-190 fits passed the nonlinear screen and eight plateaus qualified. The nonlinear choice gave no average improvement on five held-out vertical trials. |
| C | One completed nominal 500 RPM pilot and three distinct 1,000 RPM release faults across three session directories. We checked raw directories as well as the resumed checkpoint, which omitted the middle failure. The 50 selected completions across A/B/C matched their stored combined-CSV hashes. Their original passivity and scientific-acceptance flags remain unverified. |

The early low-speed data also matter. At 50 RPM, Campaign B’s four mean torque estimates ranged from 2.35 to 2.68 mN·m and did not follow an ordered progression with angle. The later matched-speed result should be reported with its speed range. [Original campaign inventory and analysis](https://github.com/andres-permuy/microg-joint-friction/blob/26887be/results/release_review_20261210/findings.md#scientific-evidence-from-the-original-three-campaigns)

## 3. The 1,000 RPM release fault and the fix

All three original releases reached roughly 990 RPM before the command to go to zero. The command was acknowledged. The applied duty continued to fall at **20 percentage points/s**. About **0.47–0.50 s** later, M1 was still active at **10.0–10.6% PWM** and **859–878 RPM**. The sampled currents were **−1.85, −1.79 and −1.82 A**, crossing the host’s **−1.78 A** cutoff. Status at the failing frames showed M1 active and M2 idle, with no controller overcurrent, over-regen or battery-high fault bit. All three recordings ended before final idle verification. The observed ramp and motor back EMF are consistent with electrical braking. The available instrumentation cannot identify the exact current path or bus transient. [Fault traces, measurements and journals](https://github.com/andres-permuy/microg-joint-friction/blob/26887be/results/release_review_20261210/findings.md#what-ended-the-three-1000-rpm-trials)

Three readbacks informed the fix. M1 was set to freewheel with zero additional idle delay **once applied duty reached zero**. S5 was configured as the voltage-clamp output. Packet 149 returned no PWM-mode payload, including on a separately authorized read, so the drive topology remained unresolved. The two current-setting words were 178 and 199. The second word’s firmware semantics did not justify treating 1.99 A as a verified regenerative limit. The controller had been power-cycled during the supply change, so the first-read warning history could not date the earlier failures. [Recorded configuration and packet interpretation](https://github.com/andres-permuy/microg-joint-friction/blob/26887be/results/release_review_20261210/findings.md#controller-clamp-and-supply) · [RoboClaw manual](https://github.com/andres-permuy/microg-joint-friction/blob/26887be/sources/hardware_specs/roboclaw_user_manual.pdf)

The revised plan sends **command 52** to zero duty at **32,768 duty counts/s**, about **100 percentage points/s**. Normal drive still uses command 32. This was a per-command change with the existing fault handling and electrical guards. Three supervised vertical pilots on the Kungber supply verified the actual applied ramp and final standstill.

| Drive | Measured plateau | First sampled zero PWM after release acknowledgement | What the recording showed |
|---|---:|---:|---|
| 3% | 105.50 RPM | 31.2 ms | Earlier 3% releases took about 150 ms. |
| 10% | 478.49 RPM | 101.1 ms | The first zero-PWM sample still had active status and −0.38 A. The next sample reported idle and 0 A. |
| 20% | 991.87 RPM | 201.5 ms | First zero PWM at 901.74 RPM. Release minimum −1.04 A. The recorder verified final standstill. |

The faster ramp is directly measured. The simultaneous change of upstream supply matters when interpreting the lower current. Even the powered plateau current differed between the battery and bench runs. No independent armature-current or transient-voltage trace was available. [Pilot comparisons and source recordings](https://github.com/andres-permuy/microg-joint-friction/blob/26887be/results/release_review_20261210/findings.md#single-authorized-validation-on-the-bench-supply)

## 4. Completing the matched ground campaign

Two initial attempts stopped on stale telemetry. The second reproduced the problem without background file transfers. Offline replay implicated cyclic garbage collection in some long pauses. We deferred it during bounded acquisition, restored it afterward, and checked frame freshness again after logging a nonzero command intent. The **50 ms** guard stayed active. After **19 completed trials**, a 60° attempt stopped during a 60.5 ms frame. Its journal localized about 56.9 ms to an SD-backed write. The controller acknowledged emergency zero and the operator confirmed physical standstill. We preserved the attempt. For the last five trials the Pi recorded to private RAM storage, then copied, checksum-verified and synced each trial to SD before starting the next. Power loss before archival can still lose the active trial. [Timing evidence, replays and recovery](https://github.com/andres-permuy/microg-joint-friction/blob/26887be/results/release_review_20261210/findings.md#matched-campaign-timing-investigation)

The revised campaign finished **24 distinct releases**, three at each of two speeds and four angles. All reached a qualified plateau and verified final standstill. Measured plateaus were **480.72–496.48 RPM** and **992.29–1,007.17 RPM**. The original electrical cutoff did not recur in the 12 nominal 1,000 RPM releases. Values below are the mean modeled net retarding torque at speeds shared by all four angles in each group, scaled by the provisional assembly inertia.

| Reference speed | 0° | 30° | 60° | 90° |
|---|---:|---:|---:|---:|
| 250 RPM, nominal 500 RPM releases | 2.511 mN·m | 2.501 mN·m | 2.383 mN·m | 2.388 mN·m |
| 600 RPM, nominal 1,000 RPM releases | 2.764 mN·m | 2.795 mN·m | 2.572 mN·m | 2.594 mN·m |

The horizontal estimate was **4.9% lower at 250 RPM** and **6.2% lower at 600 RPM** than the vertical estimate. The 60° estimate was also lower at both speeds. Angles ran in blocks in the order 0°, 90°, 30°, 60°, so run order and thermal history limit causal attribution. Stationary IMU errors were at most 1.71°. Coast surface medians spanned only 28.185–28.476 °C. A temperature coefficient and a distinct orientation-dependent imbalance signature remain unresolved. Eight of 24 individual nonlinear fits passed screening. Held-out mean error changed only from 0.648 to 0.638 rad/s² when qualifying nonlinear fits were used. The Coulomb-plus-viscous baseline is the more defensible general description across these runs. [Coefficient means, between-trial scatter and speed bands](https://github.com/andres-permuy/microg-joint-friction/blob/26887be/results/release_review_20261210/matched_24/coefficient_summary.csv) · [Held-out tests, sensor results and individual anomalies](https://github.com/andres-permuy/microg-joint-friction/blob/26887be/results/release_review_20261210/findings.md#four-angle-matched-experiment)

**Why the flight profile stayed near 500 RPM.** After the team retightened the four disk-to-collar fasteners, two clamp bolts and side fasteners, one separately authorized 30% vertical pilot reached a **1,505.50 RPM plateau** and **1,522.81 RPM peak**. Its release reached **−1.68 A**, leaving 0.10 A to the signed host guard. The team deferred 2,000 and 3,000 RPM. The operator assessed the assembly as secure through 4,000 RPM. Matt’s legacy file records 4,294 RPM at 85% duty, but ends at 1,796 RPM with PWM active and lacks a fixture or guard identifier. Neither record supplies a completed high-speed coast for this dataset. The 500 RPM profile had demonstrated enough time for spin-up, coast and verified stop in a 20 s rehearsal. [Legacy sweep and post-inspection pilot](https://github.com/andres-permuy/microg-joint-friction/blob/26887be/results/release_review_20261210/findings.md#legacy-high-speed-evidence)

## 5. Numbered parabolas and the final acrylic result

We built a separate branch with one entry script, one module per flight slot, a README for a fresh Pi, both setup scripts, pinned requirements, and hardware-free tests. An early invocation of system `python3` failed with `ModuleNotFoundError: basicmicro` after READY. The entry point now selects the checkout’s virtual environment and checks the SDK before asking the operator to arm a pass. The legacy V8.1 self-test and its V5 dependency remain on the research branch. The new checkout carries its own runtime checks. [Installation, USB checks and firmware procedure](README.md#installation-and-setup)

For code history, `e11d534` contains the release investigation and matched campaign, and `26887be` adds the ground characterization tools. On the parabola branch, `43462bf` connects the checkout Python and per-pass fitting, `73c0d66` archives ground verification, and `cf2280a` introduces the pooled figure. Commits `488ca1e`, `3032aae` and `f78a3b0` add the onset passes, finer ramp and separate first-count/confirmation markers. The resulting acrylic measurements are archived at `0d31522`.

| Slots | Current assignment |
|---|---|
| 1–3, 4–6, 7–9, 10–12 | Three independent forward coasts each at 0°, 90°, 30° and 60°, respectively. |
| 13 | Backup for a primary coast. Physically rehearsed as a repeat of 12 at 60°. |
| 14, 15, 16, 17 | Forward encoder-onset ramps at 60°, 30°, 90° and 0°, respectively. |
| 18–20 | Backups for a primary coast or onset ramp. The ground campaign used 18 for 14, 19 for 15 and 20 for 16. |

The coast plan uses 10% drive, a 650 RPM release ceiling, 750 RPM hard speed cutoff, 15 s maximum drive, and the tested command-52 rate. The host guards are ±1.78 A, 21.7–24.4 V and 40 °C motor surface. The operator enters READY at the secured latch, acquires a stationary 1 g reference, and enters START at phase entry. Reduced-g mode additionally requires a team-selected specific-force ceiling and closes the window on band exit. The limits describe the tested configuration. Each powered attempt needs its own authorization and operator presence. [Pass configuration](config/release500.json) · [Operator sequence](README.md#performing-the-experiment)

**Physical rehearsal.** All 12 primary coasts and backup 13 completed on the ground. Their plateaus were 481.4–495.6 RPM, eligible coast segments lasted 3.88–4.33 s, and standstill was verified 13.82–16.46 s after START. Every stationary orientation check was within 2° and per-pass median surface temperatures were 28.61–28.79 °C. Incorrect READY entries on passes 4 and 7 cancelled before device access. The first pass 11 timed out waiting for START. Its 6,035 samples showed zero PWM, zero encoder travel and zero speed. A separately authorized pass 11 completed. The model inventory preserves the timeout. [Per-pass table, recordings and timeout](model_results/README.md#ground-verification)

**Reading the final curve.** The pooled figure uses **14 distinct ground coasts**: the 12 primaries, backup 13, and an earlier 0° rehearsal. These are separate from the 24-trial research figure. The fit uses encoder position over the eligible forward coast, compares Coulomb-plus-viscous and Stribeck laws, and holds out entire releases to check prediction. The observations show the mean of release medians in each speed bin. The whiskers span those medians. The signed curve at right is an idealized reference. All measured coasts here were forward.

| Angle | Releases | Shared speed band | Time from 350 to 50 RPM, mean ± sample SD | Baseline net torque at 250 RPM |
|---|---:|---:|---:|---:|
| 0° | 4 | 9–406 RPM | 2.902 ± 0.048 s | 2.494 mN·m |
| 30° | 3 | 8–404 RPM | 2.884 ± 0.042 s | 2.503 mN·m |
| 60° | 4 | 10–399 RPM | 2.974 ± 0.044 s | 2.410 mN·m |
| 90° | 3 | 9–408 RPM | 3.033 ± 0.040 s | 2.366 mN·m |

The 90° coast took about **4.5% longer** than the 0° coast over the same speed interval. That comparison uses interpolated speed crossings in each release’s encoder-derived `derivatives.csv` and requires no inertia estimate. Only 0° showed lower mean held-out error with the nonlinear fit (1.286 versus 1.350 rad/s²), and even there the common speed band failed to bracket its fitted transition. At 90° the nonlinear fit put its Coulomb coefficient on the zero bound. The data establish neither a common Stribeck dip nor a full physical decomposition at all four angles. [Pooled fit coefficients, held-out scores and flags](model_results/ground/Stribeck_Model.json)

### What the startup passes added

We used the installed encoder and RoboClaw. Each ramp starts with 2 s verified at rest, steps forward duty every 0.5 s, and releases after confirmed onset, at the speed ceiling, or at the time cap. The first above-rest count is retained if the excursion persists for three samples and reaches two net counts. The 60° coarse pilot moved at its first 0.25% step. We introduced finer steps starting at 0.025%, with a 3% cap, 30 RPM release ceiling, 100 RPM hard cutoff and 6.5 s maximum drive. [Ramp schedule, onset rule and recorded fields](README.md#breakaway-passes)

| Angle and slot | Applied PWM at first count | Applied PWM at confirmation | Elapsed |
|---|---:|---:|---:|
| 0°, 17 | 0.201% | 0.250% | 520 ms |
| 60°, 14, coarse pilot | 0.250% | 0.250% | 30 ms |
| 60°, 18, fine ramp | 0.250% | 0.250% | 60 ms |
| 90°, 20, fine ramp | 0.150% | 0.501% | 1,440 ms |

The 90° run registered the earliest count by duty and required the highest duty at confirmation. Sub-count motion and the dwell schedule affect those observations. One fine completion at each of three angles gives no repeat-variability estimate. At 30°, slot 15 received a cancelled or unrecognized START. Backup 19 recorded forward onset around 0.964% PWM before release, then five reverse counts during the zero-command idle dwell. Emergency zero was acknowledged and the operator subsequently confirmed standstill. That run is retained as fault evidence and excluded from the accepted onset panel. Slot 16 selected 90° while the IMU measured 30.60° and stopped before drive. Backup 20 supplied the accepted 90° result. [Onset measurements, excluded attempts and raw files](model_results/README.md#encoder-breakaway-screens)

The added panel measures **applied PWM at detectable motion**. The moving coast curves still use the original 14 trajectories. Converting the PWM observations into calibrated zero-speed torque points would require a torque reference or independently calibrated armature-current measurement.

## 6. How the results compare with Pittman

The 9236S009-R1-SP sheet gives nominal values at 25 °C. It lists 24 V, 4,820 RPM no-load, 3,980 RPM at continuous torque, 1.8 A continuous, 0.16 A no-load, a torque constant of 45.8 mN·m/A, and a voltage constant of 4.8 V/krpm. Our speed at 10% and 20% drive is consistent in scale with these ratings. A partial-duty test cannot validate the rated full-voltage operating points. [Pittman sheet, pp. 1 and 3](https://github.com/andres-permuy/microg-joint-friction/blob/26887be/sources/hardware_specs/Ametek_Pittman_9236S009.pdf)

| Moving-loss quantity | Catalog motor | Final ground baseline across angles |
|---|---:|---:|
| Coulomb term | 5.65 mN·m | 2.25–2.33 mN·m |
| Viscous increase per 1,000 RPM | 0.374 mN·m | 0.306–0.804 mN·m |
| Predicted total at 250 RPM | 5.74 mN·m | 2.37–2.50 mN·m |

The catalog’s viscous term adds only **0.15 mN·m over 400 RPM**, so a shallow slope is physically plausible. The absolute scale shows a material discrepancy. Our 250 RPM values are only **41–44%** of the catalog prediction. Our calculation is **net retarding torque = total rotating inertia × measured deceleration magnitude**. The assumed external inertia is 0.000220 kg·m². Adding Pittman’s nominal rotor inertia of 0.00000706155 kg·m² gives a provisional total of 0.00022706155 kg·m². The external estimate lacks an independent shaft-axis measurement or uncertainty. Freewheel settings and controller telemetry also leave the residual electrical torque unquantified. The discrepancy has no established single cause. The 10 mA controller current increments and roughly 50 ms PWM-conduction averaging further limit any current-based cross-check near onset. [Motor reference and conversions](https://github.com/andres-permuy/microg-joint-friction/blob/26887be/sources/motor_model_reference.md) · [Inertia basis](https://github.com/andres-permuy/microg-joint-friction/blob/26887be/sources/rotating_inertia_reference.md) · [Basicmicro current reporting](https://resources.basicmicro.com/manual/roboclaw/operational-requirements/)

**Conclusion for flight.** The ground measurements support an association between orientation and moving drag on this assembly. If weight redistribution accounts for some of the observed spread, that part should shrink in reduced gravity. Motor brushes and bearing preload can still contribute torque. The ground data leave the sign and magnitude of the change in mean drag, static torque and low-speed curve shape undetermined. The hardware has yet to collect a reduced-gravity pass.

## 7. Reproduce the result and resume work

1. **Set up a fresh checkout.** Follow the [operator README](README.md#installation-and-setup). Run `./setup_roboclaw.sh && ./setup_platformio.sh` under the operator’s login. These install the pinned runtime and build the Teensy firmware. Firmware upload is a separate action for a replacement board or reviewed firmware change. For a hardware-free preview use `python3 run_parabola.py --slot 1 --preview`.
2. **Regenerate the acrylic figure offline.** The committed per-pass bundles contain the combined CSV, manifest, window, hashes and model, with positions and derivatives for eligible coasts. The Pi’s separate `recordings/` tree contains the full event journals, frame files, fault evidence and RAM-to-disk archive checksums. Preserve that tree as well as the results bundles. To replay a single raw capture, use `python3 run_parabola.py --slot N --replay PATH/TO/capture` with its recorded slot number. A fresh clone can reproduce the pooled figure from the committed inputs.

   ```bash
   .venv/bin/python -m pip install -r requirements-analysis.txt
   .venv/bin/python make_stribeck_model.py --mode ground --output-dir /tmp/acrylic-ground-review
   ```

3. **Repeat with brass.** Record the new disk stack, hub, fasteners, measured mass and shaft-axis inertia. Set `motor.flywheel_inertia_kg_m2` to the **external rotating assembly** in kg·m². The fitter adds rotor inertia once. Use a fresh series such as `--output recordings/brass` for every brass pass. The report checks captured configurations and rejects pooling incompatible assemblies. For the brass-only report use `.venv/bin/python make_stribeck_model.py --mode ground --series recordings/brass`. [Calibration field](config/calibration.yaml) · [Inertia calculation](src/friction.py) · [Series selection](README.md#final-stribeck-figure)
4. **Rehearse the new assembly before the matrix.** At equal speed, a higher inertia stores more energy and takes longer to coast at the same drag torque. Its inertia persists in microgravity. Check the assembled retention and guard, then verify in one separately authorized ground pass that the plateau, electrical release, low-speed crossing and standstill fit inside the 20 s window. Changing the inertia parameter updates the torque scale. Drive and release settings retain their own configuration. Keep acrylic, brass, ground and flight data identifiable.
5. **Choose follow-up measurements to match the claim.** An independent counts-per-turn check and total-inertia determination improve the absolute torque scale. A calibrated force at a known lever arm or synchronized torque reference can establish static breakaway. Repeated ramps including a valid 30° trial can test onset repeatability. An armature-current bound or independently verified open-circuit coast can constrain electrical drag. Matched, repeated temperature blocks would support a thermal coefficient. The research branch has CSV inputs for these calibrations, a 3% low-speed trial, and a 10% thermal reference. These procedures are available for new measurements. [Ground characterization procedures](https://github.com/andres-permuy/microg-joint-friction/blob/26887be/experiment_scripts/BENCH_CHARACTERIZATION.md)
6. **Before flight**, review the feature branch for integration, confirm the flight assembly and phase cue, and select the approved reduced-g specific-force ceiling. Use the 1 g stationary latch reference before phase entry. Generate the flight report with `--mode reduced-g` and compare ground and flight within matched assembly and speed bands. Historical approvals covered specific ground runs. New motion requires the operator at the guarded fixture, the independent switch, personal READY and START, and a reviewed stop after any fault.

**Handoff verification.** Both live Pi branch revisions matched the checkpoints above. The parabola branch passed all 22 hardware-free tests on the Pi. Across the 22 bundles in the ground figure inventory, all 144 listed file digests matched their archived files. A fresh offline run using the laptop’s system analysis libraries reproduced the same inventory, onset results, fit flags and rounded numerical conclusions. The largest change in mean held-out error was below 0.00000001 rad/s². Use the branch’s pinned analysis requirements when repeating the fit. This handoff used existing recordings and offline analysis.
