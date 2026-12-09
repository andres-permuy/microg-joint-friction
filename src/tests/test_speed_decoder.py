"""Regression tests for the two reverse-speed representations observed on hardware."""
import unittest
from experiment_scripts import motor_commissioning_v3 as v3


class RawFrameController:
    """Supply one recorded-style frame without accessing hardware."""
    def __init__(self, clock, raw, direction, count):
        self.clock = clock
        self.replies = {
            'ReadEncM1': (True, count, 130),
            'ReadSpeedM1': (True, raw, direction),
            'ReadPWMs': (True, 0, 0),
            'ReadCurrents': (True, 0, 0),
            'ReadMainBatteryVoltage': (True, 242),
            'ReadError': (True, v3.IDLE),
        }

    def __getattr__(self, name):
        def read(address):
            self.clock.sleep(.0005)
            return self.replies[name]
        return read


class SpeedDecoderTests(unittest.TestCase):
    def test_both_representations(self):
        for raw, direction, expected in [(0, 0, 0), (0, 1, 0), (2732, 0, 2732),
                                         (362, 1, -362), (4294967294, 1, -2),
                                         (4294967270, 1, -26), (4294967295, 1, -1)]:
            with self.subTest(raw=raw, direction=direction):
                self.assertEqual(v3.speed_signed(raw, direction), expected)

    def test_invalid_replies(self):
        for raw, direction in [(4294967294, 0), (0, 2), (-1, 1), (2**32, 1), (1.5, 0)]:
            with self.subTest(raw=raw, direction=direction):
                with self.assertRaises(v3.Fault):
                    v3.speed_signed(raw, direction)

    def run_frame(self, raw, direction, count=26784, phase='TERMINAL_SETTLING'):
        c = v3.FakeClock()
        rc = RawFrameController(c, raw, direction, count)
        j = v3.MemoryJournal()
        r = v3.Run(rc, j, clock=c, sleep=c.sleep)
        r.last = {'encoder_raw': 26786, 'encoder_time_s': -.00875,
                  'unwrapped_count': 26786, 'frame_start_s': -.01}
        r.idle_qualified = r.release_latched = True
        r.settling_started = True
        return r, j

    def test_recorded_terminal_frame(self):
        r, j = self.run_frame(4294967294, 1)
        row = r.frame('TERMINAL_SETTLING')
        self.assertEqual(row['speed_raw'], 4294967294)
        self.assertEqual(row['speed_status_raw'], 1)
        self.assertAlmostEqual(row['reported_rpm'], -.06)
        self.assertEqual(row['delta_count'], -2)
        self.assertFalse(r.stationary(row))
        self.assertTrue(any(k == 'reverse_speed_uint32_decoded' for k, _ in j.events))

    def test_speed_guards_remain_active(self):
        # Both representations of a genuine reverse 180 RPM still trip.
        for raw in (6000, 2**32-6000):
            with self.subTest(raw=raw):
                r, _ = self.run_frame(raw, 1)
                with self.assertRaisesRegex(v3.Fault, 'speed cutoff'):
                    r.frame('TERMINAL_SETTLING')
        # Low reported speed does not override a large encoder-derived speed.
        r, _ = self.run_frame(4294967294, 1, count=26686)
        with self.assertRaisesRegex(v3.Fault, 'speed cutoff'):
            r.frame('TERMINAL_SETTLING')
        # The tighter terminal ceiling remains active.
        r, _ = self.run_frame(2**32-600, 1)
        with self.assertRaisesRegex(v3.Fault, 'terminal settling speed limit'):
            r.frame('TERMINAL_SETTLING')


if __name__ == '__main__':
    unittest.main()
