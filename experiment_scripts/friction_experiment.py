#!/usr/bin/env python3
"""One fixed-duty friction experiment; combined motor/IMU/temperature capture.
No settings writes or automatic rearm. Existing hard electrical and motion
limits retained. Bench qualification must cover the original electrical envelope
and the selected duty/speed. Independent protection is required. Default is plan only.
"""
from experiment_scripts import motor_commissioning_v3 as motor
from experiment_scripts.combined_commissioning_v2 import CombinedRun, main


class ExperimentRun(CombinedRun):
    """Single fixed-duty trial, release, full stopping record, offline analysis."""
    allowed_duty_percent = (3, 4, 5)
    early_current_warning_only = True
    terminal_speed_warning_only = True
    idle_speed_direction_diagnostic = True

    def __init__(self, *args, duty_percent=3, **kwargs):
        if type(duty_percent) is not int or duty_percent not in self.allowed_duty_percent:
            raise ValueError('Fixed duty outside runner scope')
        super().__init__(*args, **kwargs)
        self.duty_percent = duty_percent

    def drive(self):
        base = self.last['unwrapped_count']
        self.final_idle = False
        self.drive_start = self.clock()
        duty = motor.raw_duty(self.duty_percent)
        self.write(duty)
        while self.clock() - self.drive_start < motor.MAX_DRIVE:
            r = self.frame('DRIVE')
            elapsed = self.clock() - self.drive_start
            rpm = r['rolling_rpm'] or 0
            if self.breakaway is None and r['unwrapped_count'] - base >= 20 and rpm >= 5:
                self.breakaway = dict(time_s=r['time_s'], command_raw=duty,
                    reported_pwm=r['reported_pwm'], displacement_counts=r['unwrapped_count']-base,
                    rolling_rpm=rpm)
                self.j.log('breakaway_screen', **self.breakaway)
            if elapsed >= .35 and abs(r['reported_pwm'] - duty) > 1:
                raise motor.Fault('applied PWM did not reach commanded step')
            # Release target is a scientific operating point, not the hard speed guard.
            # The parent frame still trips on any of the three estimates >=150 RPM.
            if max(rpm, r['reported_rpm']) >= self.target:
                return 'target_release'
            if elapsed >= .5 and self.breakaway is None:
                return 'no_breakaway_fixed_duty'
            if elapsed >= .5 and rpm < 5:
                return 'motion_lost_release'
            if elapsed >= motor.MAX_DRIVE:
                break
            if self.clock() - self.last_write >= .10:
                self.write(duty)
        return 'drive_time_cap'

    def execute(self, live):
        summary = super().execute(live)
        if summary['outcome'] == 'terminal_reversal_review' and summary['final_idle_verified'] and not summary['fault_latched']:
            summary['outcome'] = 'complete' if self.breakaway else 'no_breakaway'
        summary['commissioning_current_warning_A'] = summary.pop('early_current_trip_A')
        summary['terminal_speed_diagnostic_rpm'] = summary.pop('terminal_speed_limit_rpm')
        summary.update(experiment_policy='fixed-duty-1.1', fixed_duty_percent=self.duty_percent,
            commissioning_current_policy='warning_only', commissioning_current_warning_frames=self.current_warning_count,
            terminal_speed_policy='diagnostic_after_electrical_idle', terminal_speed_warning_frames=self.terminal_speed_warning_count,
            release_target_estimates=['rolling_rpm','reported_rpm'],
            hard_speed_estimates=['calculated_rpm','rolling_rpm','reported_rpm'],
            idle_speed_direction_policy='diagnostic_only_in_qualified_terminal_settling',
            idle_speed_direction_conflict_frames=self.speed_direction_conflict_count,
            physical_envelope_independently_verified=False)
        return summary


if __name__ == '__main__':
    raise SystemExit(main(ExperimentRun, experiment=True))
