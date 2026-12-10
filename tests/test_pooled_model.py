"""Independent trajectories with known loss coefficients for the optional final figure."""
from importlib.util import find_spec
import unittest


@unittest.skipUnless(all(find_spec(p) for p in ("numpy", "scipy", "matplotlib")),
                     "Optional offline analysis packages are not installed")
class PooledModelTests(unittest.TestCase):
    def trajectory(self, speed, excess):
        import numpy as np
        from scipy.integrate import solve_ivp
        from make_stribeck_model import Coast

        def loss(omega):
            return 6.0 + 0.075 * omega + excess * np.exp(-(omega / 11.0)**2)

        def stop(t, state):
            return state[1] - 1.0

        stop.terminal = True
        solution = solve_ivp(lambda t, state: (state[1], -loss(state[1])), (0, 10),
                             (25.0, speed), events=stop, dense_output=True, rtol=1e-11, atol=1e-12)
        time = np.linspace(0, solution.t[-1], 330)
        angle, omega = solution.sol(time)
        return Coast(str(speed), time, omega, loss(omega), angle)

    def test_recovers_known_transition_and_predicts_a_held_out_release(self):
        import numpy as np
        from make_stribeck_model import summarize

        analysis = {"friction":{"max_viscous_per_s":20},
                    "stribeck":{"max_coulomb_rad_s2":100, "max_excess_rad_s2":100,
                                "min_transition_rad_s":.1, "max_transition_rad_s":100}}
        coasts = [self.trajectory(speed, 5) for speed in (35, 41, 46)]
        summary, _ = summarize(coasts, analysis)
        fit = summary["stribeck"]
        np.testing.assert_allclose([fit[k] for k in ("c","b","excess","ws")],
                                   [6,.075,5,11], rtol=.005)
        for row in summary["folds"]:
            self.assertLess(row["stribeck_rmse_rad_s2"],row["baseline_rmse_rad_s2"])

    def test_linear_trajectory_does_not_acquire_a_spurious_dip(self):
        import numpy as np
        from make_stribeck_model import fit_models, predict

        analysis = {"friction":{"max_viscous_per_s":20},
                    "stribeck":{"max_coulomb_rad_s2":100, "max_excess_rad_s2":100,
                                "min_transition_rad_s":.1, "max_transition_rad_s":100}}
        coasts = [self.trajectory(speed, 0) for speed in (35, 41)]
        baseline, nonlinear = fit_models(coasts, analysis)
        rpm = np.linspace(12, 330, 100)
        np.testing.assert_allclose(predict(nonlinear,rpm), predict(baseline,rpm), atol=.002)
