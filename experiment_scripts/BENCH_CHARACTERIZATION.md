# Ground characterization

Run from the testing checkout using its virtual environment. The separate parabola branch owns the flight sequence and 20 s ground rehearsal. This tool makes one ground measurement at a time. Use a recorded block ID to pair repeats.

| Ground test | How to collect the input | CSV fields after `source` |
| --- | --- | --- |
| Encoder scale and direction | With motor drive isolated and position readout independently available, mark an index and count several whole turns. Record initial and final counts. Repeat in both directions from rest. Preserve the independent direction convention and raw readout. | `signed_turns,start_count,end_count` |
| Total rotating inertia | Record shaft-axis mass properties for each non-overlapping part or assembly, with CAD revision, measured mass and units. Include disks, collar, rotating fasteners and motor rotor once. Name the rotor row `rotor`. The standard uncertainty combines independent component uncertainties in quadrature. Leave unsupported uncertainty fields blank. | `component,shaft_axis_kg_m2,u_kg_m2` |
| Static breakaway | With motor drive isolated, use a calibrated tangential force measurement and measured perpendicular lever arm. Tare in position, apply force slowly after a consistent dwell, and synchronize force with first sustained encoder movement. Record the last-rest and first-motion force magnitudes for each independent start. Record force calibration, uncertainty, onset rule, dwell and shaft position in the source record. Repeat at each angle, in both directions where feasible. The reported bracket is the observed onset interval; instrument uncertainty must be propagated separately. | `angle_deg,direction,perpendicular_arm_m,last_rest_force_n,first_motion_force_n,surface_c` |
| Electrical contribution | For a complete eligible coast interval, obtain an independently calibrated, bandwidth-appropriate armature current bound and its error. Identify the capture and interval on the same clock. Use a defensible upper torque-constant bound. Compare the resulting bound to measured net drag across speed. PWM, supply current and the controller’s reported zero alone cannot supply this input. | `capture_sha256,coast_interval,max_abs_armature_a,current_error_bound_a,torque_constant_upper_nm_a` |

Every row begins with `source`, a dated reference to instrument readings, calibration or CAD. Invoke `python -m experiment_scripts.bench_characterization encoder measurements.csv`; substitute `inertia`, `breakaway` or `electrical` as appropriate. The JSON output retains the input rows. The Pittman sheet gives 500 encoder cycles per revolution, nominal rotor inertia 7.06155e-6 kg m² and nominal torque constant 0.04583 N m/A. Compare those with the assembled measurements. Leave unsupported calibration fields in the project configuration unchanged.

### Repeated moving trials

```sh
python -m experiment_scripts.bench_characterization low-speed --angle 0 --block low-A
python -m experiment_scripts.bench_characterization thermal-reference --angle 0 --block ambient-A
```

These commands preview the exact single-trial envelope. The low-speed test uses the demonstrated 3% point with a 120 RPM release ceiling. The thermal reference uses the same 10% nominal 500 RPM point at each angle. Each separately authorized physical trial requires `--run`, a named operator, an authorization reference and READY. Use the independent stop following any fault. The original signed electrical limits, plateau detector and verified RAM archive path are retained.

Collect independent starts at each latch with matched surface temperature and overlapping measured speed. Compare the low-speed curves and held-out repeats with the native Coulomb–viscous baseline before adding a Stribeck transition. For a temperature comparison, revisit the same latch and speed in at least two distinguishable stable surface-temperature blocks, replicate each block and alternate block order where feasible. Use the recorded pre/coast/post surface medians and dispersion to check whether temperatures actually separate. The thermistor is attached to the motor surface. The existing narrow range across angular blocks does not establish a thermal coefficient.
