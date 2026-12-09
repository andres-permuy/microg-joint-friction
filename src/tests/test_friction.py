"""Verify normalized position fitting and conditional inertia scaling offline."""

import copy
from math import exp, pi
import unittest

from src.config_loader import load_config, validate_config, ConfigError
from src.friction import fit_coulomb_viscous, total_inertia
from src.trajectory import EncoderObservation, TrajectoryPoint, reconstruct


def synthetic(c=2.0,b=0.4,quantized=False):
    """Generate independent analytic position samples at irregular times."""
    times = [i*.01+(i%3)*.0005 for i in range(201)]
    angles = [(10+c/b)*(1-exp(-b*t))/b-c*t/b if b else 10*t-c*t*t/2
              for t in times]
    if quantized:
        return reconstruct([EncoderObservation(t,round(a*2000/(2*pi)))
                            for t,a in zip(times,angles)],2000,.04)
    return [TrajectoryPoint(t,0,0,a,None) for t,a in zip(times,angles)]


class FrictionTests(unittest.TestCase):
    """Check moving-model recovery, coverage, signed motion and calibration."""

    def setUp(self):
        self.analysis = load_config("analysis")
        self.calibration = load_config("calibration")
        self.calibration["motor"]["flywheel_inertia_kg_m2"] = .00022

    def fit(self,points):
        return fit_coulomb_viscous(points,self.analysis,self.calibration)

    def test_inertia(self):
        """Include the rotor exactly once; unknown external inertia stays unknown."""
        self.assertAlmostEqual(total_inertia(self.calibration,self.analysis),.00022706155)
        self.calibration["motor"]["flywheel_inertia_kg_m2"] = None
        self.assertIsNone(total_inertia(self.calibration,self.analysis))
        fit = self.fit(synthetic())
        self.assertIsNone(fit.equivalent_coulomb_nm)
        self.assertAlmostEqual(fit.coulomb_rad_s2,2,places=5)

    def test_exact(self):
        """Recover known coefficients from irregular position samples."""
        fit = self.fit(synthetic())
        self.assertAlmostEqual(fit.coulomb_rad_s2,2,places=5)
        self.assertAlmostEqual(fit.viscous_per_s,.4,places=5)
        self.assertAlmostEqual(fit.initial_omega_rad_s,10,places=5)
        self.assertLess(fit.position_rmse_rad,1e-7)
        self.assertAlmostEqual(fit.equivalent_coulomb_nm,2*.00022706155,places=9)
        self.assertFalse(fit.boundary_hit)

    def test_quantized(self):
        """Recover coefficients with nominal encoder quantization."""
        fit = self.fit(synthetic(quantized=True))
        self.assertLess(abs(fit.coulomb_rad_s2-2),.05)
        self.assertLess(abs(fit.viscous_per_s-.4),.01)
        self.assertLess(fit.position_rmse_rad,.002)

    def test_zero_viscous(self):
        """Allow the Coulomb-only boundary without division by zero."""
        fit = self.fit(synthetic(b=0))
        self.assertAlmostEqual(fit.coulomb_rad_s2,2,places=5)
        self.assertAlmostEqual(fit.viscous_per_s,0,places=6)
        self.assertTrue(fit.boundary_hit)

    def test_short(self):
        """Do not fit short trajectories just because there are many observations."""
        with self.assertRaisesRegex(ValueError,"samples"):
            self.fit(synthetic()[:10])
        with self.assertRaisesRegex(ValueError,"duration"):
            self.fit(synthetic()[:40])

    def test_gap(self):
        """Reject a segment with a gap or a distinct origin."""
        rows = synthetic()
        with self.assertRaisesRegex(ValueError,"discontinuity"):
            self.fit(rows[:50]+rows[60:])
        rows[50] = TrajectoryPoint(rows[50].time_s,0,1,rows[50].angle_rad,None)
        with self.assertRaisesRegex(ValueError,"discontinuity"):
            self.fit(rows)

    def test_no_span_or_reverse(self):
        """Reject constant speed and negative moving-window estimates."""
        rows = synthetic()
        with self.assertRaisesRegex(ValueError,"speed span"):
            self.fit([TrajectoryPoint(p.time_s,0,0,10*p.time_s,None) for p in rows])
        with self.assertRaisesRegex(ValueError,"forward"):
            self.fit([TrajectoryPoint(p.time_s,0,0,-p.angle_rad,None) for p in rows])

    def test_config(self):
        """Reject invalid numerical search and inertia settings."""
        for key,value in (("min_samples",3),("max_viscous_per_s",0),
                          ("nominal_rotor_inertia_kg_m2",-1)):
            cfg=copy.deepcopy(self.analysis)
            cfg["friction"][key]=value
            with self.assertRaises(ConfigError):
                validate_config("analysis",cfg)


if __name__ == "__main__":
    unittest.main()
