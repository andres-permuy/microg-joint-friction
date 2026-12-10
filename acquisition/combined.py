#!/usr/bin/env python3
"""Phase 9B bridge: V3 zero-only release lifecycle + native Teensy/IMU/temperature capture.
Default is plan only. No settings writes, no automatic rearm. Not a safety interlock.
Run as a module from the repository root. Analysis is offline, after motor closure.
"""
from dataclasses import asdict
import csv
from statistics import fmean
import sys

from acquisition import motor as v3
from src.config_loader import load_config
from src.imu import Imu
from src.thermistor import Thermistor
from src.roboclaw_interface import MotorFrame
from src.motor_telemetry import MotorTelemetry

REVISION = '9B-combined-2'
SENSOR_TIMEOUT_S = .015  # In-memory transport setting only, NOT a hard deadline.
MAX_COMBINED_S = .05


def configs():
    return {name: load_config(name) for name in ('hardware','calibration','control','analysis')}


def check_envelope(cfg):
    """Refuse drift between the V3 command policy and current YAML."""
    hw, cal = cfg['hardware'], cfg['calibration']
    rc, safety = hw['roboclaw'], hw['safety']
    expected = {'ReadVersion': (rc['expected_firmware'],),
        'ReadM1MaxCurrent': tuple(rc['expected_m1_current_limits_ca']),
        'GetPWMIdle': tuple(rc['expected_pwm_idle']), 'GetTimeout': (rc['expected_timeout_s'],),
        'ReadMinMaxMainVoltages': tuple(rc['expected_main_voltage_limits_dv']),
        'ReadEncoderModes': tuple(rc['expected_encoder_modes']),
        'ReadPinFunctions': tuple(rc['expected_pin_functions'])}
    if (expected != v3.EXPECTED or (rc['port'],rc['address'],rc['baud_rate']) != (v3.PORT,v3.ADDRESS,38400)
        or rc['expected_idle_status'] != v3.IDLE or safety['allow_motor_motion']
        or (safety['motor_current_limit_a'],safety['regen_current_limit_a'],
            safety['min_bus_voltage_v'],safety['max_bus_voltage_v'],safety['idle_current_tolerance_a']) != (1.78,.99,21.7,24.4,.05)
        or safety['max_telemetry_gap_s'] < MAX_COMBINED_S
        or MotorTelemetry(hw,cal).cpr != v3.CPR):
        raise ValueError('Configuration diverges from V3; review live envelope before using this bridge')


class EvidenceJournal:
    """Tee exact V3 SDK transaction windows into the native MotorFrame adapter."""
    def __init__(self, journal):
        self.journal = journal
        self.reads = {}
    def log(self, kind, **data):
        if kind == 'read' and data['method'] in v3.READS:
            self.reads[data['method']] = data.copy()
        self.journal.log(kind, **data)
        if kind == 'fault' and isinstance(self.journal,v3.Journal):
            print('FAULT: '+str(data.get('reason'))+'; independent stop required; do not rerun automatically.',file=sys.stderr,flush=True)
    def motor_frame(self, row):
        windows = {k:(round(x['start_s']*1e9),round(x['end_s']*1e9)) for k,x in self.reads.items()}
        if set(windows) != set(v3.READS):
            raise v3.Fault('Missing raw motor transaction windows')
        return MotorFrame(row['encoder_raw'],row['encoder_status_raw'],row['speed_raw'],row['speed_status_raw'],
            (row['reported_pwm'],row['pwm_m2']), (row['current_raw_ca'],row['current_m2_raw_ca']),
            row['voltage_raw_dv'],row['status_raw'],round(row['frame_start_s']*1e9),
            round(row['frame_end_s']*1e9),windows)


class CombinedRun(v3.Run):
    """Single serial owner for each device. V3 checks precede sensor requests.

    Any acquisition fault propagates to V3's latched zero-only fallback. No
    sensor I/O is attempted on a motor frame rejected by V3. An early current trip can permit bounded read-only
    observation after a zero ACK. The motor-only raw evidence still exists in events.jsonl and frames.csv in that case.
    """
    max_drive_frame_age_s = MAX_COMBINED_S

    def __init__(self, rc, journal, teensy, cfg, orientation=None, **kwargs):
        self.evidence = EvidenceJournal(journal)
        super().__init__(rc,self.evidence,**kwargs)
        self.teensy = teensy
        self.imu = Imu(cfg['hardware'],cfg['calibration'])
        self.thermistor = Thermistor(cfg['hardware'],cfg['calibration'])
        self.native = MotorTelemetry(cfg['hardware'],cfg['calibration'])
        self.previous_sensor = self.previous_motor = None
        self.device_elapsed_us = 0
        self.combined = []
        self.orientation = orientation
        self.orientation_screen = None
    def frame(self, phase):
        self.evidence.reads.clear()
        before = len(self.rows)
        record = {'phase':phase,'motor_frame_index':before,'motor_raw':None,'motor':None,
                  'teensy_raw':None,'imu':None,'thermistor':None,'timing':{},'accepted':False,'error':None}
        try:
            row = super().frame(phase)  # Includes all V3 motor safety checks.
            motor = self.evidence.motor_frame(row)
            record['motor_raw'] = asdict(motor)
            record['motor'] = asdict(self.native.convert(motor,self.previous_motor))
            if self.previous_motor is not None and record['motor']['encoder_delta_counts'] != row['delta_count']:
                raise v3.Fault('Native and commissioning encoder deltas disagree')
            sensor = self.teensy.read_sample()
            record['teensy_raw'] = asdict(sensor)
            end_ns = round(self.clock()*1e9)
            if not motor.host_end_ns <= sensor.host_start_ns <= sensor.host_end_ns <= end_ns:
                raise v3.Fault('Invalid sequential motor/Teensy timing')
            enc = motor.transaction_windows_ns['ReadEncM1']
            encoder_mid = sum(enc)//2
            sensor_mid = (sensor.host_start_ns+sensor.host_end_ns)//2
            timing = record['timing']
            timing.update(encoder_host_midpoint_ns=encoder_mid,teensy_host_midpoint_ns=sensor_mid,
                          host_midpoint_skew_ms=(sensor_mid-encoder_mid)/1e6,
                          combined_duration_ms=(end_ns-motor.host_start_ns)/1e6,
                          device_delta_us=None,identical_adjacent_imu_raw=None)
            if self.previous_sensor is not None:
                old = self.previous_sensor
                if sensor.sequence != (old.sequence+1)%2**32:
                    raise v3.Fault('Teensy sequence discontinuity')
                delta = (sensor.device_time_us-old.device_time_us)%2**32
                if not 0 < delta < 2**31:
                    raise v3.Fault('Teensy timestamp discontinuity')
                self.device_elapsed_us += delta
                timing['device_delta_us'] = delta
                timing['identical_adjacent_imu_raw'] = (old.imu_valid and sensor.imu_valid and
                    old.accel_raw==sensor.accel_raw and old.gyro_raw==sensor.gyro_raw)
            timing['device_elapsed_us'] = self.device_elapsed_us
            errors = []
            for key, converter in (('imu',self.imu),('thermistor',self.thermistor)):
                try: record[key] = asdict(converter.convert(sensor))
                except ValueError as e: errors.append(f'{key}: {e}')
            if errors: raise v3.Fault('; '.join(errors))
            if (self.clock()-row['frame_start_s'] > MAX_COMBINED_S or
                (sensor.host_end_ns-sensor.host_start_ns)/1e9 > MAX_COMBINED_S):
                raise v3.Fault('Combined telemetry timing limit')
            record['accepted'] = True
            self.previous_sensor,self.previous_motor = sensor,motor
            return row
        except BaseException as exc:
            record['error'] = f'{type(exc).__name__}: {exc}'
            # If V3 rejected a complete motor frame, retain it without requesting sensors.
            if len(self.rows)>before and record['motor_raw'] is None:
                try:
                    motor = self.evidence.motor_frame(self.rows[-1])
                    record['motor_raw'] = asdict(motor)
                    if isinstance(exc,v3.EarlyCurrentTrip):
                        # The rejected motor frame is still a valid encoder baseline.
                        # Do not request Teensy data until zero is acknowledged.
                        record['motor'] = asdict(self.native.convert(motor,self.previous_motor))
                        self.previous_motor = motor
                except Exception: pass
            raise
        finally:
            if len(self.rows)==before: record['motor_frame_index'] = None
            self.combined.append(record)
            self.j.log('combined_frame',**record)
    def write(self, duty):
        # Recheck combined freshness immediately before any nonzero request.
        if duty and (not self.combined or not self.combined[-1]['accepted'] or
                     self.clock()-self.last['frame_start_s'] > MAX_COMBINED_S):
            raise v3.Fault('Stale combined telemetry before nonzero command')
        return super().write(duty)
    def preflight(self):
        super().preflight()
        # Stationary fixture check only; no gravity/angle estimate during motion.
        values = [r['imu']['accel_g'] for r in self.combined if r['accepted']]
        self.orientation_screen = self.imu.estimate_fixture_orientation(tuple(fmean(v[i] for v in values) for i in range(3)))
        self.j.log('stationary_orientation_screen',**self.orientation_screen)
        if self.orientation is not None and self.orientation_screen['matched_nominal_angle_deg'] != self.orientation:
            raise v3.Fault('Stationary IMU fixture orientation does not match operator label')


def export_combined(records, motor_rows, path):
    """Derived flat view; nested raw records remain in events.jsonl."""
    rows=[]
    for r in records:
        idx=r['motor_frame_index']; m=motor_rows[idx] if idx is not None else {}
        s=r['teensy_raw'] or {}; imu=r['imu'] or {}; therm=r['thermistor'] or {}; timing=r['timing']
        flat={**m,'combined_accepted':r['accepted'],'combined_error':r['error'],'motor_frame_index':idx,
              'teensy_sequence':s.get('sequence'),'teensy_device_time_us':s.get('device_time_us'),
              'teensy_imu_valid':s.get('imu_valid'),'teensy_host_start_ns':s.get('host_start_ns'),
              'teensy_host_end_ns':s.get('host_end_ns'),
              'accel_bias_applied':imu.get('accel_bias_applied'),'gyro_bias_applied':imu.get('gyro_bias_applied'),**timing,**therm}
        for i in range(5): flat[f'thermistor_adc_{i}']=(s.get('thermistor_adc') or (None,)*5)[i]
        for name,source in [('accel_raw',s),('gyro_raw',s),('accel_g',imu),('gyro_deg_s',imu),('accel_m_s2',imu),('gyro_rad_s',imu)]:
            for i,axis in enumerate('xyz'): flat[f'{name}_{axis}']=(source.get(name) or (None,)*3)[i]
        rows.append(flat)
    if rows:
        keys=list(dict.fromkeys(k for r in rows for k in r))
        with path.open('x',newline='') as f:
            w=csv.DictWriter(f,fieldnames=keys); w.writeheader(); w.writerows(rows)
