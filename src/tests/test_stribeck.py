"""Validate fixed-exponent nonlinear fitting against synthetic encoder trajectories."""

import copy
from math import exp, pi
import unittest

from src.config_loader import load_config, validate_config, ConfigError
from src.stribeck import fit_stribeck, normalized_loss
from src.trajectory import TrajectoryPoint, EncoderObservation, reconstruct
from src.tests.test_friction import synthetic


def nonlinear_positions(quantized=False):
    """Generate an independent finer-step moving trajectory with known losses."""
    speed, angle, time = 12., 0., 0.
    rows = []
    def loss(v):
        return -1-4*exp(-(v/4)**2)-.12*v
    while speed > 1.2:
        rows.append(TrajectoryPoint(time,0,0,angle,None))
        interval = .01 + (len(rows)%3-1)*.0005
        h = interval/20
        for _ in range(20):
            k1 = loss(speed)
            v2 = speed+h*k1/2
            k2 = loss(v2)
            v3 = speed+h*k2/2
            k3 = loss(v3)
            v4 = speed+h*k3
            k4 = loss(v4)
            angle += h*(speed+2*v2+2*v3+v4)/6
            speed += h*(k1+2*k2+2*k3+k4)/6
        time += interval
    if quantized:
        return reconstruct([EncoderObservation(p.time_s,round(p.angle_rad*2000/(2*pi)))
                            for p in rows],2000,.04)
    return rows


class StribeckTests(unittest.TestCase):
    """Check parameter recovery, model limitations and conditional torque scaling."""

    def setUp(self):
        self.analysis = load_config('analysis')
        self.calibration = load_config('calibration')
        self.calibration['motor']['flywheel_inertia_kg_m2'] = .00022

    def fit(self,rows):
        return fit_stribeck(rows,self.analysis,self.calibration)

    def test_exact(self):
        """Recover four known coefficients using actual irregular timestamps."""
        fit = self.fit(nonlinear_positions())
        for actual,expected in ((fit.coulomb_rad_s2,1),(fit.excess_rad_s2,4),
                                (fit.viscous_per_s,.12),(fit.transition_rad_s,4)):
            self.assertAlmostEqual(actual,expected,places=5)
        self.assertTrue(fit.converged)
        self.assertTrue(fit.transition_covered)
        self.assertEqual(fit.interpretation_flags,())
        self.assertLess(fit.position_rmse_rad,1e-7)
        self.assertAlmostEqual(fit.equivalent_low_speed_limit_nm,5*.00022706155,places=9)

    def test_quantized(self):
        """Retain useful parameter recovery with integer encoder counts."""
        fit = self.fit(nonlinear_positions(True))
        for actual,expected,tolerance in ((fit.coulomb_rad_s2,1,.05),(fit.excess_rad_s2,4,.1),
                                         (fit.viscous_per_s,.12,.01),(fit.transition_rad_s,4,.05)):
            self.assertLess(abs(actual-expected),tolerance)
        self.assertLess(fit.position_rmse_rad,.002)
        self.assertGreater(fit.relative_rmse_improvement,.9)

    def test_baseline(self):
        """Flag an exact Coulomb-viscous trajectory rather than infer a transition."""
        fit = self.fit(synthetic())
        self.assertIn('limited improvement over Coulomb-viscous baseline',fit.interpretation_flags)
        self.assertLess(fit.position_rmse_rad,1e-6)

    def test_coverage(self):
        """Reject short traces and flag a transition outside the observed speed band."""
        with self.assertRaises(ValueError):
            self.fit(nonlinear_positions()[:40])
        self.analysis['stribeck']['max_transition_rad_s'] = .5
        fit = self.fit(nonlinear_positions())
        self.assertFalse(fit.transition_covered)
        self.assertIn('transition not bracketed by observed speeds',fit.interpretation_flags)

    def test_unknown_inertia(self):
        """Keep normalized parameters when no torque scaling is available."""
        self.calibration['motor']['flywheel_inertia_kg_m2'] = None
        fit = self.fit(nonlinear_positions())
        self.assertIsNone(fit.equivalent_low_speed_limit_nm)
        self.assertAlmostEqual(fit.excess_rad_s2,4,places=5)

    def test_loss(self):
        """Evaluate the forward loss law and reject invalid or stationary input."""
        self.assertAlmostEqual(normalized_loss(4,1,4,.12,4),1+4*exp(-1)+.48)
        for omega in (0,-1,float('nan')):
            with self.assertRaises(ValueError):
                normalized_loss(omega,1,4,.12,4)

    def test_config(self):
        """Reject invalid iteration, transition and integration settings."""
        for key,value in (('max_iterations',0),('min_transition_rad_s',101),
                          ('integration_step_s',.1),('min_relative_rmse_improvement',1)):
            cfg=copy.deepcopy(self.analysis)
            cfg['stribeck'][key]=value
            with self.assertRaises(ConfigError):
                validate_config('analysis',cfg)


if __name__ == '__main__':
    unittest.main()
