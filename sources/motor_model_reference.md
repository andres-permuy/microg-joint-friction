# Pittman motor reference model

Source: `sources/hardware_specs/Ametek_Pittman_9236S009.pdf`, p. 1, product details for 9236S009-R1-SP. Confirm the installed full model suffix. These are nominal manufacturer values, not measured apparatus calibration or operating authorization.

## Reference parameters

Conversion: 1 oz-force inch = 0.00706155 N m; 1 krpm = 1000 × 2π/60 rad/s.

| Parameter | Datasheet | SI reference |
|---|---:|---:|
| Torque constant Kt | 6.49 oz-in/A | 0.04582946 N m/A |
| Voltage constant Ke | 4.8 V/krpm | 0.04583662 V s/rad |
| Motor constant Km | 4.11 oz-in/√W | 0.0290230 N m/√W |
| Coulomb friction Tc | 0.8 oz-in | 0.00564924 N m |
| Viscous damping b | 0.053 oz-in/krpm | 3.57394e-6 N m s/rad |
| Rotor inertia Jm | 0.001 oz-in-s² | 7.06155e-6 kg m² |
| Terminal resistance | 2.49 Ω | 2.49 Ω |
| Inductance | 2.6 mH | 0.0026 H |
| No-load current | 0.16 A | 0.16 A |
| No-load speed | 4820 RPM | 504.749 rad/s |
| Continuous torque | 9.5 oz-in | 0.0670847 N m |
| Continuous current | 1.8 A | 1.8 A |
| Rated speed | 3980 RPM | 416.785 rad/s |
| Continuous output power | 28 W | 28 W |
| Nominal supply | 24 V | 24 V |
| Electrical time constant | 1.1 ms | 0.0011 s |
| Mechanical time constant | 8.4 ms | 0.0084 s |
| Thermal time constant | 14 min | 840 s |
| Thermal resistance | 14 °C/W | 14 K/W |
| Maximum winding temperature | 155 °C | 428.15 K |
| Encoder | E30B, 500 CPR | provisional 2000 counts/rev with ×4 quadrature; verify |

No breakaway torque, Stribeck velocity or transition exponent is specified. No uncertainty, orientation or test-temperature conditions for the friction constants are supplied on the product table. Peak ratings are not experiment limits.

## Model and intended use

With signed shaft velocity ω (rad/s), acceleration α, and independently calibrated signed mean armature current I:

- Electromagnetic torque = Kt I.
- Lumped loss torque = Kt I − (Jm + Jflywheel + Jhub + other rotating inertia) α − external shaft torque.
- At valid steady plateaus with negligible external torque, lumped loss ≈ Kt I.
- Nominal moving motor loss: Tc sign(ω) + b ω (nonzero ω only).
- Possible Stribeck extension: [Tc + (Ts − Tc) exp(−(|ω|/ωs)^p)] sign(ω) + b ω. Do not infer static friction from moving plateaus, or identify extra parameters without appropriate low-speed data.

Compare measured total loss against the nominal motor baseline; any residual includes brush, bearing, aerodynamic, mounting, temperature and modeling effects, not solely gravity-dependent friction. Do not subtract manufacturer friction and then describe the residual as total friction. Fit independent orientation comparisons at matched actual speeds and comparable thermal conditions. Use manufacturer coefficients as initial guesses or sensitivity-analysis anchors, not exact fixed truths or invented statistical priors. Keep calibration.yaml measured fields unset until verified.

| RPM | Nominal moving loss (mN m) | Equivalent current (A) |
|---:|---:|---:|
| 100 | 5.687 | 0.12408 |
| 500 | 5.836 | 0.12735 |
| 1000 | 6.024 | 0.13143 |
| 1500 | 6.211 | 0.13552 |
| 4820 | 7.453 | 0.16263 |

These are model predictions, not data. At 4820 RPM, Kt × 0.16 A = 7.333 mN m, close to the 7.453 mN m nominal loss model. At the rated point, the same simplified model predicts approximately 75.35 mN m output torque versus the listed 67.08 mN m. Do not force exact consistency between rounded manufacturer parameters or treat the model as calibration evidence.

## Instrumentation limits

Source: `sources/hardware_specs/roboclaw_user_manual.pdf`, Current Reporting (p. 11), commands 16/18 (p. 71), 49 (p. 74), 90 (p. 76). The controller reports motor current in 10 mA increments, samples during PWM on-time, and describes approximately 50 ms averaging. A fresh USB transaction does not imply an independent current measurement. Current increment corresponds to ~0.4583 mN m at nominal Kt. Nominal viscous increase between 500 and 1500 RPM is ~0.3743 mN m (~8.17 mA), less than one reporting increment. Averaging may improve resolution if the signal traverses quantization levels, but does not establish accuracy or recover unobserved sub-code variations. Calibrate current sign, offset, gain and effective averaging with a suitable bidirectional PWM armature-current reference; battery current is not a substitute. Preserve signed readings, zeros, and actual timing. The nominal motor thermal parameters concern the winding; the taped thermistor measures a surface proxy.

## Next gates

Verify encoder counts per mechanical revolution and both directions under a safe motor-isolation procedure. Compare direct speed to interval encoder speed and an independent speed reference where available. Investigate legacy current discrepancy before powered trials. Do not expand the motor envelope until independent isolation, guard, clamp and stop behavior are verified. Use raw reported-current comparisons as exploratory evidence if calibration instrumentation is unavailable; label torque estimates nominal and unvalidated.
