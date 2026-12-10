# Per-pass results

Each archived pass has a folder under `ground/` or `reduced-g/`. The name includes the slot and a digest of the input and analysis version. Replaying the same pass verifies and reuses its result. Historical ground captures without flight slots are labeled separately.

Open **model.svg** to see the measured encoder trajectory, residuals and loss versus speed. **model.json** contains the Coulomb–viscous and moving Stribeck coefficients, the fit preference, any interpretation flags or exclusion reason. A numerical Stribeck fit can be weakly identified. The moving low-speed limit is distinct from static breakaway. Torque values are conditional on the provisional assembly inertia.

The full combined sensor CSV, capture manifest, window bounds and SHA-256 checksums accompany each result. Eligible fits also include `positions.csv`, `derivatives.csv` and `curve.csv`. The source recorder retains its complete transaction journal under the selected recordings directory. Faulted or ineligible attempts receive a status record; plots require an eligible fit.
