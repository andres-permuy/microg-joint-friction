# Microgravity joint friction · parabola passes

Run the selector from the Pi checkout. It asks for the pass and operating mode.

```sh
cd /home/stribeck/microg_project/microg-parabola
../microg-joint-friction/.venv/bin/python run_parabola.py
```

Choose one pass. Confirm the latch, guard, encoder, independent stop and authorization at the fixture. Enter your name and the exact READY prompt. After the stationary 1 g IMU reference, enter START at the intended phase entry. END closes the science window early. The runner continues observing the wheel through reported standstill and the post-stop dwell. A backup always asks which primary to repeat. Enter a blank answer to leave it unused.

| Passes | Fixture | Experiment |
| --- | --- | --- |
| 1–3 | 0° | One nominal 500 RPM release per pass |
| 4–6 | 90° | Same |
| 7–9 | 30° | Same |
| 10–12 | 60° | Same |
| 13–20 | Selected primary's latch | Backup, one manually selected repeat |

### Modes

- Choose preview at the menu or supply `--preview`. A direct `--slot` selection defaults to preview. `--slot 7` selects directly. `--slot 13 --repeat 7` selects a backup and its primary.
- `--ground` records a timed 20 s rehearsal under terrestrial gravity.
- `--reduced-g --max-g VALUE` requires a team-selected specific-force acceptance ceiling in g and independent approval for the apparatus and operating environment. Start the stationary preflight under 1 g within 60 s of the anticipated entry. START must arrive inside the selected band. The first band exit, END or 20 s deadline closes the window. The IMU measures specific force at the frame, including vibration. Its stationary orientation estimate uses the preflight reference. The recorded start is the Pi's receipt of the operator cue; independent aircraft trajectory data can refine the phase boundaries later.
- `--replay /path/to/combined_capture` reads a capture with its manifest and combined CSV. Historical 1 g trials use a synthetic 20 s window from the first preflight encoder sample. New captures use their recorded phases. The report gives eligible moving samples, overlap, full-stop time and hashes of both inputs. The normalized drag analysis and model fitting live on `stribeck_testing`.

The 10% duty request, measured plateau, 650 RPM release ceiling, 750 RPM hard cutoff, 15 s drive cap, command-52 release at 32,768 duty counts/s and 50 ms telemetry guard follow the tested Pi acquisition at `stribeck_testing@e11d534`. Host limits are ±1.78 A and 21.7–24.4 V. The thermistor monitors the motor surface with a 40 °C guard. The Pittman sheet lists motor ratings and nominal 500 CPR at the encoder. The RoboClaw manual describes idle/freewheel and PWM-sampled motor current. Independent armature current, true peak bus voltage and absolute assembled friction torque remain unmeasured.

### Recordings and recovery

Each attempt reserves `recordings/{ground,reduced-g}/pass_NN` once. `attempt.json` records the selected primary, software revision and RAM staging path. Motor, encoder, IMU and thermistor transactions are journaled in RAM. After closing the devices the runner copies the recording, checks SHA-256 and syncs it to disk. The capture includes raw events, frame tables, config and manifest. `window.json` summarizes the eligible coast. A fault or failed archive leaves the attempt reserved. Check physical standstill and review the evidence before separately authorizing a backup. Pi power loss before archiving can lose the active recording. Keep the same output root for a campaign; use a fresh `--output` for a separately identified rehearsal series.

### Offline verification

Use Python 3.11 or newer with `requirements.txt`, or use the existing Pi virtual environment. From the branch root run `python -m unittest discover -s tests -v`. The fixtures exercise software states and fault behavior. Instrumented ground rehearsals and actual reduced-gravity records are separate evidence.
