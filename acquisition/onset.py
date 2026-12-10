"""Forward, single-attempt PWM ramp to detectable motion with the acrylic assembly."""
import csv
import math
from copy import deepcopy

from acquisition import motor
from acquisition.window import WindowRun, EndOfDrive

KIND = 'encoder-onset-v1'
ANGLES = {14: 60, 15: 30, 16: 90, 17: 0}
REST_S = 2.0
STEP_S = 0.5
STEPS_PERCENT = (0.025, 0.05, 0.075, 0.10, 0.125, 0.15, 0.20, 0.25, 0.5, 1.0, 2.0, 3.0)
CAP_PERCENT = 3
POINT = dict(id='encoder_onset', mode='coast', duty_percent=CAP_PERCENT, target_rpm=30,
             drive_s=6.5, trials=1, max_speed_rpm=100)
MOTOR_REFERENCE = {
    'part': 'Pittman 9236S009-R1-SP', 'nominal_temperature_c': 25,
    'pdf': 'https://github.com/andres-permuy/microg-joint-friction/blob/26887be/sources/hardware_specs/Ametek_Pittman_9236S009.pdf',
    'pdf_sha256': 'f2f1c6d46d0ba0886ece724deafaa590b4bdc2d37e11c015129168b4dde3d831',
    'encoder_model': 'E30B', 'encoder_cycles_per_rev': 500, 'nominal_quadrature_factor': 4,
    'torque_constant_oz_in_per_A': 6.49, 'terminal_resistance_ohm': 2.49,
    'inductance_mH': 2.6, 'electrical_time_constant_ms': 1.1, 'back_emf_V_per_krpm': 4.8,
    'coulomb_oz_in': 0.8, 'viscous_oz_in_per_krpm': 0.053, 'motor_rotor_inertia_oz_in_s2': 0.001,
}


def onset_plan(release_plan):
    plan = deepcopy(release_plan)
    plan['points'] = [dict(POINT)]
    plan['envelope'].update(max_speed_rpm=POINT['max_speed_rpm'], max_drive_s=POINT['drive_s'],
                            max_duty_percent=CAP_PERCENT)
    plan['onset_protocol'] = dict(method=KIND, minimum_rest_s=REST_S, step_s=STEP_S,
                                  steps_percent=list(STEPS_PERCENT), persistent_frames=3, minimum_counts=2)
    return plan


class OnsetDetector:
    """Three frames above rest, reaching two counts. Retain the first crossing and its predecessor."""
    def __init__(self, rest):
        self.base = int(rest['unwrapped_count'])
        self.previous = rest
        self.first = self.before = None
        self.frames = 0

    def update(self, row):
        displacement = int(row['unwrapped_count']) - self.base
        if displacement > 0:
            if self.frames == 0:
                self.first, self.before = row, self.previous
            self.frames += 1
        else:
            self.frames = 0
        self.previous = row
        if self.frames < 3 or displacement < 2:
            return None
        def sample(r):
            return {k: float(r[k]) for k in ('encoder_time_s','pwm_time_s','current_time_s',
                                             'current_A','voltage_V','reported_pwm','command_raw','unwrapped_count')}
        return dict(preceding=sample(self.before), first=sample(self.first), confirmed=sample(row),
                    counts_at_confirmation=displacement,
                    applied_pwm_percent=100*int(self.first['reported_pwm'])/32767)


class OnsetRun(WindowRun):
    def drive(self):
        rest_start = self.clock()
        try:
            while self.clock()-rest_start < REST_S:
                row = self.frame('BREAKAWAY_REST')
                if not self.stationary(row):
                    raise motor.Fault('Movement or bridge activity during startup rest')
                if self.window.end is not None:
                    return 'phase_exit_release'
            detector = OnsetDetector(self.last)
            self.final_idle = False
            self.drive_start = self.clock()
            for percent in STEPS_PERCENT:
                if self.clock()-self.drive_start >= self.drive_cap:
                    return 'drive_time_cap'
                command = motor.raw_duty(percent)
                self.write(command)
                step_start = self.clock()
                while True:
                    row = self.frame('DRIVE')
                    elapsed = self.clock()-step_start
                    if row['reported_pwm'] > command+1 or (elapsed >= .1 and abs(row['reported_pwm']-command)>1):
                        raise motor.Fault('Applied PWM differs from onset ramp')
                    self.breakaway = detector.update(row)
                    if self.breakaway:
                        self.j.log('encoder_onset', **self.breakaway)
                        return 'encoder_onset'
                    if max(row['reported_rpm'], row['rolling_rpm'] or 0) >= self.target:
                        return 'speed_ceiling_release'
                    if self.clock()-self.drive_start >= self.drive_cap:
                        return 'drive_time_cap'
                    if elapsed >= STEP_S:
                        break
                    if self.clock()-self.last_write >= .1:
                        self.write(command)
            return 'no_confirmed_onset_at_cap'
        except EndOfDrive:
            return 'phase_exit_release'

    def execute(self, live):
        result = super().execute(live)
        result.pop('fixed_duty_percent', None)
        result['experiment_kind'] = KIND
        if result['reason'] == 'no_confirmed_onset_at_cap' and result['final_idle_verified'] and not result['fault_latched']:
            result['outcome'] = 'complete'
        return result


def review(source, manifest):
    """Reconstruct onset from archived encoder and PWM samples in the accepted phase."""
    window = manifest['phase_window']
    angle = manifest['operator_orientation_deg']
    reason = manifest['reason']
    excluded = dict(usable_window=False, reason=reason)
    if (manifest['outcome'] != 'complete' or manifest['fault_latched'] or not manifest['final_idle_verified']
            or reason not in ('encoder_onset', 'no_confirmed_onset_at_cap')):
        return excluded
    if (manifest['research_point'] != POINT or manifest['nominal_cpr'] != 2000
            or manifest['orientation_screen']['matched_nominal_angle_deg'] != angle):
        raise ValueError('Inconsistent onset capture configuration')
    with (source/'combined.csv').open(newline='') as stream:
        rows = list(csv.DictReader(stream))
    if (not len(rows) == manifest['combined_accepted'] == manifest['combined_attempts']
            or any(r['combined_accepted'] != 'True' for r in rows)):
        raise ValueError('Incomplete combined samples in onset capture')
    rest = [r for r in rows if r['phase'] == 'BREAKAWAY_REST']
    drive = [r for r in rows if r['phase'] == 'DRIVE']
    if not rest or not drive:
        raise ValueError('Onset recording missing rest or drive')
    start, end = window['start_monotonic_s'], window['end_monotonic_s']
    if start is None or end is None or not 0 < end-start <= 20.000001:
        raise ValueError('Invalid recorded onset window')
    for r in rest + drive:
        encoder, sensor = float(r['encoder_time_s']), float(r['teensy_host_midpoint_ns'])*1e-9
        force = math.hypot(*(float(r['accel_g_'+k]) for k in 'xyz'))
        if (not start <= encoder <= sensor < end or r['teensy_imu_valid'] != 'True'
                or not math.isfinite(force) or (window['max_specific_force_g'] is not None and force > window['max_specific_force_g'])):
            return dict(usable_window=False, reason='Ramp or confirmation outside accepted phase')
    detector = OnsetDetector(rest[-1])
    event = None
    for r in drive:
        event = detector.update(r)
        if event:
            break
    if event != manifest.get('breakaway_screen') or bool(event) != (reason == 'encoder_onset'):
        raise ValueError('Live and replayed encoder onset disagree')
    peak = max(int(r['reported_pwm']) for r in drive)
    if not event and abs(peak-motor.raw_duty(CAP_PERCENT))>1:
        raise ValueError('Recorded cap not reached')
    return dict(usable_window=True, status='detected' if event else 'no_confirmed_onset_at_cap',
                event=event, peak_applied_pwm_percent=100*peak/32767,
                nominal_deg_per_count=360/manifest['nominal_cpr'],
                temperature_c_at_first_count=float(detector.first['temperature_c']) if event else None,
                protocol=manifest['research_plan']['onset_protocol'], motor_reference=MOTOR_REFERENCE,
                breakaway_torque_mNm=None)
