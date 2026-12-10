# Wide-speed research profile

This is a proposed scientific matrix, not an assembly operating certificate. The old research-matrix-1 plans retain their existing speed, duty, time, current, ramp and pause limits. The new `profile: wide-speed-1` expands software scope but requires separately qualified limits and ramp evidence. No controller settings are written. Remain at the apparatus with guarding and independent stop established. A reported 5000 RPM test with vibration is not a mechanical speed rating.

## Design

`plans/research_wide_speed.json` proposes 10%, 20%, 40% and 60% fixed-duty plateau-then-coast trials, three per point, at each of the four fixture angles (48 total). Historical feedforward speed data in `config/control.yaml` suggest approximately 489, 998, 2021 and 3044 RPM respectively; the latter two are linear interpolations, not verified performance. `target_rpm` is the scientific release ceiling, not a regulated speed setpoint. Plateau completion or drive timeout initiates zero-duty release. The recorded speeds, not names, are the independent variable. A failed plateau qualification is retained as a scientific outcome, not a hardware fault. Existing 120–190 RPM recordings remain separate. A dedicated slow torque ramp for static friction is not part of this update: calibrated armature current or an independent torque measurement is still needed for an absolute breakaway torque.

Wide-profile fields `max_speed_rpm`, `max_duty_percent`, `max_drive_s`, `max_surface_temp_c`, `min_reported_current_a`, `min_pwm_ramp_up_pp_s`, `min_pwm_ramp_down_pp_s`, and `max_release_observation_s` require actual team-qualified limits. `ramp_reference` identifies measured/configured minimum ramp rates. Historical ramp behavior was about 20 percentage points/s, not a current verified minimum. The scope validation accepts target speeds up to rated-load 3980 RPM, hard speed ceiling up to 4820 RPM (nominal no-load speed, not a safe assembly rating), duty up to 100%, time up to 60 s, stop observation up to 120 s. The proposed 3400 RPM science release ceiling needs headroom below an independently qualified hard limit. Current and voltage limits stay unchanged; the candidate uses the already supported signed reported-current floor -1.78 A only with review reference. Surface temperature is not winding temperature. The prior overspeed discrepancies are not suppressed: all three estimators still enforce the hard ceiling. Higher duty uses a ramp-aware PWM verification deadline and a release deadline computed from the qualified minimum ramp rate with a small allowance; release progress is monitored, and standstill/idle confirmation is unchanged. The controller's actual zero-PWM behavior may reduce the useful coastdown starting speed substantially. Do not describe electrical idle as independently proven passivity.

## Commands

From repo root, no hardware access:

```
python -m unittest src.tests.test_wide_speed -v
python -m experiment_scripts.research_campaign --plan experiment_scripts/plans/research_wide_speed.json
```

Copy candidate plan and enter actual qualified fields, including ramp evidence, current review reference and any reduced operating points needed to respect the assembled apparatus. No values are auto-approved by this file. The previous 220 RPM/8 s plan cannot be reused for these points. Start a new pilot after qualification, not a resume of a different plan:

```
python -m experiment_scripts.research_campaign --plan experiment_scripts/plans/research_wide_speed_qualified.json --run --pilot
```

Review each point's raw release, peak RPM, voltage/current, applied PWM, IMU disturbance and final idle. Resume the exact resulting checkpoint without `--pilot` only after review. Faults stop the session with no retry; `--defer-point` remains available for a separately reviewed later session. Every trial keeps raw events, motor/combined CSV and manifest, pre/post IMU, raw thermistor and preliminary prefix/plateau audit. Model fitting is deferred for wide-profile recordings, not rejected. The new profile uses a 2 s inter-trial pause after the existing verified standstill and post-stop acquisition; select a longer pause if the qualified repetitive-use or thermal conditions require it. No pause after final trial or before an orientation prompt. Aggregate plots only at group/session end; checkpoints saved every trial. Existing profiles still fit every trial and retain their configured pauses.

## Offline fitting

After acquisition, on Pi or on a laptop with matching repo and all referenced capture folders under the same results directory:

```
python -m experiment_scripts.research_fit_campaign results/research_campaign_<ID>
```

If relocated, specify `--data-root /path/to/results`. The offline command verifies recorded SHA-256, plan and configuration, writes new per-trial derived reports and a separate `research_offline_*` summary, never overwriting raw CSV, manifest or capture checkpoint. If a campaign spans multiple resumed sessions, copy every referenced session directory. A separate thermal campaign with at least five independent same-condition trials and a measured temperature span is required for the existing thermal association screen. No heater or target temperature is commanded. IMU's 104 Hz ODR cannot resolve all harmonics at 3000 RPM (50 Hz fundamental near Nyquist); use it for stationary orientation and descriptive disturbance, not a high-speed vibration safety instrument. Current is an uncalibrated signed controller report, not an absolute torque measurement.
