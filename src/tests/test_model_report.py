"""Validate descriptive model comparison and dependency-free exports."""

import csv
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree

from src.config_loader import load_config
from src.model_report import compare_models, write_tables, write_svg
from src.tests.test_stribeck import nonlinear_positions


class ModelReportTests(unittest.TestCase):
    """Check that plots and residuals correspond to the actual fitted data."""

    @classmethod
    def setUpClass(cls):
        cls.analysis=load_config('analysis')
        cls.calibration=load_config('calibration')
        cls.points=nonlinear_positions(True)
        cls.report=compare_models(cls.points,cls.analysis,cls.calibration)

    def test_comparison(self):
        """Use identical timestamps and recover the original model residuals."""
        r=self.report
        self.assertEqual(r['preference'],'stribeck_screening_preferred')
        self.assertEqual(len(r['positions']),len(self.points))
        for model in ('baseline','stribeck'):
            residuals=[p[f'{model}_residual_rad'] for p in r['positions']]
            rmse=(sum(x*x for x in residuals)/len(residuals))**.5
            self.assertAlmostEqual(rmse,r[model]['position_rmse_rad'],places=9)

    def test_curve(self):
        """Limit curves to observed speeds and retain conditional inertia scaling."""
        r=self.report
        self.assertEqual(len(r['curve']),201)
        self.assertAlmostEqual(r['curve'][0]['speed_rpm'],r['observed_speed_rpm'][0])
        self.assertAlmostEqual(r['curve'][-1]['speed_rpm'],r['observed_speed_rpm'][1])
        for p in r['curve']:
            self.assertAlmostEqual(p['stribeck_conditional_mnm'],p['stribeck_rad_s2']*r['stribeck']['total_inertia_kg_m2']*1000)

    def test_short(self):
        """Do not produce predictions for an excluded segment."""
        r=compare_models(self.points[:10],self.analysis,self.calibration)
        self.assertEqual(r['status'],'excluded')
        self.assertFalse(r['curve'])
        self.assertFalse(r['positions'])

    def test_baseline_fallback(self):
        """Keep a valid baseline when nonlinear fitting is unavailable."""
        with patch('src.model_report.fit_stribeck',side_effect=ValueError('test exclusion')):
            r=compare_models(self.points,self.analysis,self.calibration)
        self.assertEqual(r['preference'],'baseline_only_available')
        self.assertEqual(r['stribeck_error'],'test exclusion')
        self.assertTrue(all(p['stribeck_rad'] is None for p in r['positions']))

    def test_export(self):
        """Write exact CSV row counts and a well-formed standalone SVG."""
        with tempfile.TemporaryDirectory() as directory:
            folder=Path(directory)
            write_tables(self.report,folder)
            write_svg(self.report,folder/'comparison.svg','Synthetic <test>')
            for key in ('positions','derivatives','curve'):
                with (folder/f'{key}.csv').open() as file:
                    self.assertEqual(len(list(csv.DictReader(file))),len(self.report[key]))
            self.assertTrue(ElementTree.parse(folder/'comparison.svg').getroot().tag.endswith('svg'))


if __name__=='__main__':
    unittest.main()
