"""Offline checks for signed encoder reconstruction and local angle fitting."""

import copy
import math
import unittest

from src.config_loader import load_config, validate_config, ConfigError
from src.trajectory import EncoderObservation, TrajectoryPoint, reconstruct, local_motion


class TrajectoryTests(unittest.TestCase):
    """Verify timing, quantization, window support and direction preservation."""

    def setUp(self):
        self.cfg = load_config("analysis")

    def test_wrap(self):
        """Retain signed motion through both register rollovers."""
        rows = [EncoderObservation(i*.01,c) for i,c in enumerate((2**32-2,1,2**32-1))]
        points = reconstruct(rows,2000,.04)
        self.assertAlmostEqual(points[1].angle_rad,3*math.pi/1000)
        self.assertAlmostEqual(points[2].angle_rad,math.pi/1000)
        self.assertAlmostEqual(points[1].interval_rpm,9)
        self.assertAlmostEqual(points[2].interval_rpm,-6)

    def test_gaps(self):
        """Do not infer displacement or velocity across flagged and long gaps."""
        points = reconstruct([EncoderObservation(0,0),EncoderObservation(.01,3),
            EncoderObservation(.10,100),EncoderObservation(.11,200,True)],2000,.04)
        self.assertEqual([p.segment for p in points],[0,0,1,2])
        self.assertIsNone(points[2].interval_rpm)
        self.assertEqual(points[-1].angle_rad,0)

    def test_irregular_quadratic(self):
        """Recover exact derivatives on a nonuniform analytic trajectory."""
        times = [i*.01+(i%3)*.001 for i in range(100)]
        points = [TrajectoryPoint(t,0,0,10*t-2*t*t,None) for t in times]
        estimates = local_motion(points,self.cfg)
        self.assertGreater(len(estimates),70)
        for e in estimates:
            self.assertAlmostEqual(e.omega_rad_s,10-4*e.time_s,places=9)
            self.assertAlmostEqual(e.alpha_rad_s2,-4,places=8)

    def test_quantized_trajectory(self):
        """Estimate deceleration from integer counts without taking two raw differences."""
        cpr=2000
        rows = [EncoderObservation(i*.01,round((10*i*.01-2*(i*.01)**2)*cpr/(2*math.pi))) for i in range(100)]
        est = local_motion(reconstruct(rows,cpr,.04),self.cfg)
        self.assertGreater(len(est),70)
        self.assertLess(abs(sum(e.alpha_rad_s2 for e in est)/len(est)+4),.15)
        self.assertLess(max(abs(e.omega_rad_s-(10-4*e.time_s)) for e in est),.03)

    def test_no_cross_gap(self):
        """Exclude windows at either side of a discontinuity, without interpolating."""
        rows = [EncoderObservation(i*.01,i*3,i==50) for i in range(100)]
        est = local_motion(reconstruct(rows,2000,.04),self.cfg)
        self.assertTrue(est)
        self.assertFalse(any(.44<e.time_s<.56 for e in est))

    def test_sparse(self):
        """Reject one-sided or undersampled windows."""
        rows = [EncoderObservation(i*.03,i) for i in range(5)]
        self.assertEqual(local_motion(reconstruct(rows,2000,.04),self.cfg),[])

    def test_signed_derivatives(self):
        """Preserve acceleration sign and negative velocity in the estimator."""
        pts = [TrajectoryPoint(i*.01,0,0,-4*i*.01+(i*.01)**2,None) for i in range(80)]
        est=local_motion(pts,self.cfg)
        self.assertTrue(est)
        self.assertTrue(all(e.omega_rad_s<0 and e.alpha_rad_s2>0 for e in est))

    def test_invalid(self):
        """Reject duplicate time, malformed counts and ambiguous half-register displacement."""
        for rows in ([EncoderObservation(0,0),EncoderObservation(0,1)],
                     [EncoderObservation(0,0),EncoderObservation(.01,2**31)],
                     [EncoderObservation(float('nan'),0)], [EncoderObservation(0,True)]):
            with self.assertRaises(ValueError):
                reconstruct(rows,2000,.04)

    def test_config(self):
        """Reject impossible fit parameters."""
        for key,value in (("min_samples",2),("max_gap_s",.15),("min_coverage_fraction",1.1),("min_rpm",0)):
            cfg=copy.deepcopy(self.cfg)
            cfg["trajectory"][key]=value
            with self.assertRaises(ConfigError):
                validate_config("analysis",cfg)
