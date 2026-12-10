# Research matrix — experimental campaign B

This update builds on the working `fixed-duty-1.1` experiment and Campaign A. It does not write controller settings, modify YAML, change the current/voltage limits, or change the native friction fitting thresholds. The old entry points retain their previous 150 RPM guard and 2.5 s drive cap. New research profiles can supply a different speed guard and bounded drive time **only as a team-qualified envelope**. The numerical input bounds (300 RPM, 12 s, 5% duty) are the scope of this software revision, not hardware ratings. A profile file is not evidence of physical qualification.

## Design

- `research_trial.py`: one fixed-duty coast or steady-state trial. Reuses actual combined motor/Teensy acquisition, raw logging, zero-only release, full settling observation and native offline models. In plateau mode the native detector requires a full 1 s stable window, 0.5 s confirmation and 1 s measurement. Speed target is an upper release ceiling, not closed-loop control. A time-cap release with no plateau is preserved as a scientific outcome.
- `research_campaign.py`: one pilot per point at the first fixture orientation, then seeded interleaving of points within each orientation, configurable repeats, checkpoint resume, console logs, automatic aggregate CSV and SVG files. No automatic retry following a fault. A post-stop orientation mismatch stops the campaign for review and retains the trial but excludes its model from aggregate curves.
- New plan: 5 reference 120 RPM trials (4% duty, 2.5 s cap), 5 candidate 190 RPM trials (5% duty, 4 s cap), 3 plateau trials (3% duty, 120 RPM release ceiling, 8 s cap), per orientation. Total 52. These are proposed experimental points, not verified safe operating conditions. No deliberate thermal heating or higher power is automatically commanded outside the plan. The high speed is chosen to investigate roughly 1.5 s usable coastdown if previous deceleration is comparable; actual performance is unknown.
- Reference-only plan: 5 trials per orientation at the previously demonstrated 4% / 120 RPM point, 150 RPM guard and 2.5 s cap. Still requires real team review of the electrical excursion history and a surface temperature limit.

## Setup and operation

Install the ZIP at the repo root with `python -m zipfile -e /tmp/research_matrix_update.zip .`. Run `python -m unittest src.tests.test_research_matrix -v` (12 methods). Run all tests with `python -m unittest discover -s src/tests -v` if desired. No new dependencies.

Preview the unfilled template (no hardware access):

```bash
python -m experiment_scripts.research_campaign --plan experiment_scripts/plans/research_matrix.json
```

Copy the template to a reviewed profile (e.g. `experiment_scripts/plans/research_matrix_qualified.json`). The team must enter real `qualified_by`, `qualification_reference`, `max_speed_rpm`, `max_drive_s`, `max_surface_temp_c`, and adjust requested points to match the actual qualified assembly. Qualification needs to cover the rotating assembly/fixture at each angle, release overshoot, independent stopping and electrical protection, including previously observed -1.06/-1.04 A trips. The reference must point to actual evidence, not just an assertion of successful low-speed operation. Surface limit must be suitable for the assembled apparatus and sensor location; it is not the winding limit. The script refuses an incomplete profile, points over the approved drive cap, or target speed without at least max(20 RPM, 10% of hard limit) headroom. Headroom is a conservative software planning rule, not a guarantee of transient speed. No limits are silently raised.

With the team-qualified envelope and independent stop/encoder verified, at the bench:

```bash
python -m experiment_scripts.research_campaign --plan experiment_scripts/plans/research_matrix_qualified.json --run --pilot
```

Pilot prompts for authorization before each point at the first orientation. Inspect each manifest, raw files, report and actual stopping behavior before approving another point. If the expanded operating point needs changing, update the plan and begin a separate checkpoint; do not mix different profiles. After a successful pilot, review durations, currents, peak speeds, temperatures, and scientific screening. Resume the identical plan using the printed pilot campaign directory:

```bash
python -m experiment_scripts.research_campaign --resume /path/to/pilot_campaign --run
```

Replace the example path with the real directory, or use `--resume "$(ls -td results/research_campaign_*/ | head -n 1)"` if the pilot is the most recent campaign. A new directory references all previously completed data and retains previous attempts. Never leave the apparatus unattended; independent stop required for a fault or interruption. A failed trial does not automatically restart. Review the cause before resuming. A no-breakaway, faulted or missing-report run is not counted as completed. A captured trial without a model or plateau is counted as a capture, not a successful model; no silent data-dependent replacement. If offline analysis fails, raw capture remains; use existing `combined_commissioning_v2 --analyze <actual directory>` to regenerate the report and import the complete trial with `--existing` in a new campaign of the identical plan. `--existing` may also import separately collected research pilots with the same plan hash. Do not combine data from different thermistor mounts or plans.

## Scientific data and interpretation

Every accepted combined frame retains raw thermistor ADC, resistance and nominal temperature, IMU raw and converted three-axis acceleration/gyro, signed controller current, PWM, bus voltage, encoder and timestamps. Stationary orientation is estimated against the existing vertical reference before and after each trial; motion-phase acceleration is not interpreted as gravity orientation. Drive acceleration residual RMS relative to the preflight mean and gyro RMS are coarse motion metrics (not calibrated vibration spectra). Temperature medians are per phase; drive MAD/min/max and flags identify isolated excursions (absolute deviation greater than max(0.5 C, 5 scaled MAD)). No raw points are discarded. Trailing 1 s surface-temperature median is compared to the approved limit during preflight/drive (at least five samples); it is not a fast overtemperature interlock. Thermal paste improves contact qualitatively but does not establish calibrated winding temperature or thermal response. A per-trial surface temperature delta is recorded; no intentional heating cycle is part of this script.

The previous 12 trials had very little temperature variation. Thermal associations are descriptive within angle and point, against preflight and coast-candidate median temperature, for fitted viscous coefficient and conditional torque at 50 RPM. Require >=5 trials and >=1 C observed temperature span; these are analysis screens, not sufficient evidence of a causal relationship. Report regression slope and ordinary least-squares slope SE; baseline-boundary counts remain visible because constrained zero coefficients complicate interpretation. If thermal spread remains narrow, collect a separate supervised session at a different naturally occurring, approved surface-temperature range using the identical plan and sensor attachment. Use offline aggregation, not an unattended heating command. No inference of viscosity-temperature law from these data alone.

Outputs: `campaign.json`, `plan.json`, `trials.csv` (including source hashes, initial relative encoder phase, actual release speed, current, temperature, IMU, plateau and fit fields), `orientation_summary.csv`, `common_domain_curves.csv`, `thermal_associations.csv`, `curve_baseline_<point>.svg`. When preferred nonlinear models exist, `preferred_nonlinear_curves.csv` and `curve_stribeck_<point>.svg` contain **only** those models, over their common measured domain. Sample SD bands show trial scatter, not full uncertainty. Baseline and nonlinear models are never pooled. All individual native reports and raw evidence are retained. Neither fitting success nor a complete recording establishes passive mechanical friction, calibrated current/CPR/inertia, or a gravity-dependent effect. Static tilt is a loading proxy, not microgravity. Temperature/initial phase covariates are recorded; causality and imbalance separation still need analysis.

Offline comparison of complete recordings from the same plan and attachment: `python -m experiment_scripts.research_campaign --analyze-existing DIR1 DIR2 ...` (replace paths with real directories). Never use an offline aggregation checkpoint as a live resume. Campaign A remains a separate reference because the thermistor attachment changed. No dependence on a new plotting package.
