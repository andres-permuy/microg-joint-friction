"""One operator-cued window. Timestamps are seconds on the Pi monotonic clock."""
import math
import select
import sys

from acquisition import motor
from acquisition.trial import ResearchRun


def terminal_cue():
    if not select.select([sys.stdin], [], [], 0)[0]:
        return None
    line = sys.stdin.readline()
    return line.strip().upper() if line else 'DISCONNECT'


class Window:
    def __init__(self, max_g):
        if max_g is not None and not 0 < max_g < 1:
            raise ValueError('Specify a reduced-g acceptance ceiling between zero and one g')
        self.max_g = max_g
        self.start = self.end = self.reason = None

    def start_at(self, now, force):
        if self.start is not None:
            raise ValueError('Window already used')
        if not math.isfinite(force) or (self.max_g is not None and force > self.max_g):
            raise ValueError('START outside selected specific-force band')
        self.start = now

    def observe(self, now, force, cue=None):
        if self.end is not None:
            return
        if self.start is None or now < self.start or not math.isfinite(force):
            raise ValueError('Invalid window observation')
        if now >= self.start + 20:
            self.end, self.reason = self.start + 20, '20 s elapsed'
        elif cue in ('END', 'DISCONNECT') or (self.max_g is not None and force > self.max_g):
            self.end, self.reason = now, cue or 'specific-force exit'


class EndOfDrive(Exception):
    pass


class WindowRun(ResearchRun):
    def __init__(self, *args, window, cue=terminal_cue, **kwargs):
        super().__init__(*args, **kwargs)
        self.window, self.cue = window, cue

    def force_g(self):
        return math.hypot(*self.combined[-1]['imu']['accel_g'])

    def preflight(self):
        super().preflight()  # Includes stationary orientation under 1 g.
        print('Stationary reference acquired. Enter START at phase entry, or END to cancel.', flush=True)
        start = self.clock()
        while self.clock() - start < 60:  # Bound RAM use while waiting for the cue.
            row = self.frame('WAIT_FOR_START')
            if not self.stationary(row):
                raise motor.Fault('Motion before START')
            cue = self.cue()
            if cue == 'START':
                self.window.start_at(self.clock(), self.force_g())
                self.j.log('phase_start', monotonic_s=self.window.start, max_specific_force_g=self.window.max_g)
                return
            if cue is not None:
                raise motor.Fault('Start cancelled or unrecognized cue')
        raise motor.Fault('No START within the 60 s recording budget')

    def frame(self, phase):
        # Apply the existing surface-temperature guard also while waiting.
        row = super().frame(phase)
        if phase in ('WAIT_FOR_START','BREAKAWAY_REST') and self.temp_window:
            from statistics import median
            if median(x[1] for x in self.temp_window) >= self.plan['envelope']['max_surface_temp_c']:
                raise motor.Fault('Surface temperature limit during stationary reference')
        w = self.window
        if w.start is not None and w.end is None:
            sample_time = self.combined[-1]['timing']['teensy_host_midpoint_ns'] / 1e9
            w.observe(sample_time, self.force_g(), self.cue())
            if w.end is not None:
                self.j.log('phase_end', monotonic_s=w.end, reason=w.reason)
        if phase == 'DRIVE' and w.end is not None:
            raise EndOfDrive()
        return row

    def write(self, duty):
        if duty and (self.window.start is None or self.window.end is not None
                     or self.clock() >= self.window.start + 20):
            raise EndOfDrive()
        return super().write(duty)

    def drive(self):
        try:
            return super().drive()
        except EndOfDrive:
            return 'phase_exit_release'

    def release(self):
        super().release()  # Includes standstill and post-stop dwell even beyond phase exit.
        while self.window.end is None:
            if not self.stationary(self.frame('WINDOW_IDLE')):
                raise motor.Fault('Standstill lost while completing phase recording')

    def execute(self, live):
        result = super().execute(live)
        result['phase_window'] = dict(start_monotonic_s=self.window.start,
                                      end_monotonic_s=self.window.end,
                                      exit_reason=self.window.reason,
                                      max_specific_force_g=self.window.max_g,
                                      environment='ground_rehearsal' if self.window.max_g is None else 'operator_cued_reduced_g')
        return result
