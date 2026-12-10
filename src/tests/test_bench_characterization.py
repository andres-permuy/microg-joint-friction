import unittest

from experiment_scripts.bench_characterization import calculate, bench_plan
from experiment_scripts.research_trial import validate_plan


class BenchCharacterizationTests(unittest.TestCase):
    def test_indexed_turns_across_counter_wrap(self):
        row = dict(source='indexed test', signed_turns='-2', start_count='15',
                   end_count=str((15-4000) % 2**32))
        result = calculate('encoder',[row])[0]
        self.assertEqual(result['signed_counts_per_revolution'],2000)
        self.assertTrue(result['direction_matches'])
        row['signed_turns'] = '2'
        self.assertFalse(calculate('encoder',[row])[0]['direction_matches'])

    def test_unknown_inertia_uncertainty_stays_unknown(self):
        parts = [dict(source='test rotor',component='rotor',shaft_axis_kg_m2='0.000007',u_kg_m2=''),
                 dict(source='test CAD',component='disk stack',shaft_axis_kg_m2='0.00022',u_kg_m2='0.00001')]
        total = calculate('inertia',parts)
        self.assertIsNone(total['independent_standard_uncertainty_kg_m2'])
        self.assertAlmostEqual(total['total_kg_m2'],0.000227)
        with self.assertRaises(ValueError):
            calculate('inertia',parts+[parts[0]])

    def test_static_force_bracket(self):
        row = dict(source='synchronized test',angle_deg='30',direction='forward',perpendicular_arm_m='.05',
                   last_rest_force_n='.1',first_motion_force_n='.2',surface_c='25')
        lo,hi = calculate('breakaway',[row])[0]['observed_onset_bracket_nm']
        self.assertAlmostEqual(lo,.005)
        self.assertAlmostEqual(hi,.01)
        row['first_motion_force_n'] = '0.05'
        with self.assertRaises(ValueError):
            calculate('breakaway',[row])

    def test_armature_bound_requires_evidence(self):
        row = dict(source='test instrument',capture_sha256='a'*64,coast_interval='12.2 to 14.5 s',
                   max_abs_armature_a='.01',current_error_bound_a='.01',torque_constant_upper_nm_a='.05')
        self.assertAlmostEqual(calculate('electrical',[row])[0]['electromagnetic_torque_upper_nm'],.001)
        row['capture_sha256'] = 'unknown'
        with self.assertRaises(ValueError):
            calculate('electrical',[row])

    def test_single_point_profile_and_fresh_qualification(self):
        for kind,duty in [('low-speed',3),('thermal-reference',10)]:
            plan = bench_plan(kind,60)
            with self.assertRaises(ValueError):
                validate_plan(plan,True)
            live = bench_plan(kind,60,'offline operator','fixture test')
            self.assertEqual(live['orientations'],[60])
            self.assertEqual(len(live['points']),1)
            self.assertEqual(live['points'][0]['duty_percent'],duty)
            self.assertEqual(live['points'][0]['trials'],1)
