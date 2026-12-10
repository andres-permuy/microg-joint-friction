#!/usr/bin/env python3
"""Phase 9B bridge: V3 zero-only release lifecycle + native Teensy/IMU/temperature capture.
Default is plan only. No settings writes, no automatic rearm. Not a safety interlock.
Run as a module from the repository root. Analysis is offline, after motor closure.
"""
import argparse
from dataclasses import asdict
from copy import deepcopy
import csv
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import json
from pathlib import Path
import signal
from statistics import fmean
import sys
import time
from uuid import uuid4

from experiment_scripts import motor_commissioning_v3 as v3
from src.config_loader import load_config, validate_config
from src.imu import Imu
from src.thermistor import Thermistor
from src.teensy_interface import TeensyInterface
from src.roboclaw_interface import MotorFrame
from src.motor_telemetry import MotorTelemetry
from src.steady_state import SteadyStateDetector, PlateauObservation, EncoderPlateauSpeed, WideEncoderPlateauSpeed
from src.coastdown import ReleaseSample, assess_release
from src.trajectory import EncoderObservation, reconstruct
from src.model_report import compare_models, write_tables, write_svg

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


def analyze_rows(rows, manifest, cfg, output, *, fit_models=True):
    """Offline only. Audit entire release; explicitly separate faulted prefix fits.

    Never promote a rejected release to an accepted physical friction result.
    Uses only the first contiguous forward candidate and the unchanged native
    fitting constraints, not an optimized selection chosen for a good fit.
    """
    report={'source_outcome':manifest.get('outcome'),'passive_coast_verified':False,
            'cpr_calibrated':False,'inertia_provisional':True,'accepted_scientific_trial':False,
            'analysis_scope':'exploratory forward prefix; not a qualified friction measurement',
            'release_audit':None,'model':None,'plateau':None,
            'fault_latched':manifest.get('fault_latched',manifest.get('outcome')=='fault'),
            'reported_standstill_verified':manifest.get('final_idle_verified',False),
            'terminal_reversal':manifest.get('terminal_reversal')}
    # Legacy recordings retain the original floor. For research recordings,
    # use the actual recorded live threshold for the release audit, while
    # retaining the stricter electrical-idle evidence and native fit criteria.
    current_floor=-.99
    if manifest.get('reported_current_policy')=='research-profile-floor-1':
        limits=manifest['current_cutoffs_A']
        floor=manifest['research_envelope'].get('min_reported_current_a',-.99)
        if (type(floor) not in (int,float) or not -1.78<=floor<=-.99
                or limits != [round(floor*100)/100,1.78]
                or not abs(floor-round(floor*100)/100)<1e-9):
            raise ValueError('Invalid captured research current envelope')
        current_floor=limits[0]
    report['capture_current_cutoffs_A']=[current_floor,1.78]
    audit_hw=deepcopy(cfg['hardware'])
    audit_hw['safety']['regen_current_limit_a']=-current_floor
    detector=SteadyStateDetector(cfg['control'])
    def number(r,k): return float(r[k])
    def integer(r,k): return int(r[k])
    policy=manifest.get('plateau_speed_policy','legacy-rolling')
    estimators={EncoderPlateauSpeed.POLICY:EncoderPlateauSpeed,
                WideEncoderPlateauSpeed.POLICY:WideEncoderPlateauSpeed}
    if policy != 'legacy-rolling' and policy not in estimators:
        raise ValueError('Unknown captured plateau speed policy')
    plateau_speed=estimators[policy](manifest['nominal_cpr']) if policy in estimators else None
    report['plateau_speed_policy']=policy
    for r in rows:
        if r['phase']!='DRIVE': continue
        if str(r.get('combined_accepted','True')).lower()!='true':
            detector.reset()
            if plateau_speed is not None: plateau_speed.reset()
            continue
        t=number(r,'encoder_time_s')
        if plateau_speed is not None:
            rpm=plateau_speed.update(t,integer(r,'unwrapped_count'))
        else:
            rpm=None if r.get('rolling_rpm') in ('',None) else number(r,'rolling_rpm')
        if rpm is None: detector.reset(); continue
        value=detector.update(PlateauObservation(t,rpm,integer(r,'command_raw'),integer(r,'reported_pwm')))
        report['plateau']=asdict(value)
    release=[r for r in rows if r['phase'] in ('RELEASE','COAST_CANDIDATE','TERMINAL_SETTLING','POST_STANDSTILL','FAULT_OBSERVE')]
    if release:
        samples=[ReleaseSample(number(r,'encoder_time_s'),integer(r,'encoder_count'),number(r,'reported_rpm'),
            integer(r,'reported_pwm'),number(r,'current_A'),number(r,'voltage_V'),integer(r,'status_raw'),True,
            str(r.get('combined_accepted','True')).lower()!='true') for r in release]
        report['release_audit']=assess_release(samples,audit_hw,cfg['control'])
        if report['fault_latched']:
            report['release_audit']['latched_fault_at_capture']=True
    prefix=[]; started=False; last=None
    # Require uninterrupted recorded electrical idle dwell before candidate.
    idle_since=None; floor=cfg['analysis']['trajectory']['min_rpm']; maxgap=cfg['analysis']['trajectory']['max_gap_s']
    for r in release:
        if r['phase'] in ('TERMINAL_SETTLING','POST_STANDSTILL','FAULT_OBSERVE'): break
        t=number(r,'encoder_time_s')
        valid=(str(r.get('combined_accepted','True')).lower()=='true' and integer(r,'command_raw')==0
               and integer(r,'reported_pwm')==integer(r,'pwm_m2')==0
               and abs(integer(r,'current_raw_ca'))<=5 and abs(integer(r,'current_m2_raw_ca'))<=5
               and integer(r,'status_raw')==v3.IDLE and 21.7<=number(r,'voltage_V')<=24.4)
        gap=last is not None and not 0<t-last<=maxgap; last=t
        # Never resume a scientific segment after a failed or reversed release sample.
        if (gap or str(r.get('combined_accepted','True')).lower()!='true'
            or number(r,'reported_rpm')<0 or integer(r,'delta_count')<0
            or integer(r,'status_raw') not in (v3.IDLE,v3.ACTIVE)
            or not 21.7<=number(r,'voltage_V')<=24.4
            or not current_floor<=number(r,'current_A')<=1.78): break
        if not valid:
            if started or r['phase']=='COAST_CANDIDATE': break
            idle_since=None; continue
        if idle_since is None: idle_since=t
        if r['phase']!='COAST_CANDIDATE':
            if started: break
            continue
        if number(r,'reported_rpm')<floor or integer(r,'delta_count')<0 or r.get('rolling_rpm') in ('',None) or number(r,'rolling_rpm')<floor:
            break
        if t-idle_since<cfg['control']['simulation']['freewheel_dwell_s']:
            if started: break
            continue
        started=True; prefix.append(EncoderObservation(t,integer(r,'encoder_count')))
    if manifest.get('experiment_policy') in ('fixed-duty-1','fixed-duty-1.1','research-matrix-1'):
        report['capture_complete'] = (manifest.get('outcome') == 'complete' and
            manifest.get('final_idle_verified') is True and not report['fault_latched'])
        report['release_audit_scope'] = ('Legacy forward-only audit: a terminal reversal can reject it '
            'without invalidating the earlier exploratory forward prefix or completed stopping record.')
    report['prefix_samples']=len(prefix)
    report['prefix_duration_s']=prefix[-1].time_s-prefix[0].time_s if len(prefix)>1 else 0
    report['model_fit_deferred']=not fit_models
    if prefix and not fit_models:
        report['reason']='Model fitting deferred; prefix and plateau screening complete'
    elif prefix:
        points=reconstruct(prefix,int(manifest.get('nominal_cpr',v3.CPR)),maxgap)
        model=compare_models(points,cfg['analysis'],cfg['calibration'])
        report['model']=model
        if model['status']=='exploratory':
            write_tables(model,output)
            write_svg(model,output/'net_retarding_model.svg','Exploratory net retarding model (passivity unverified)')
    else: report['reason']='No continuous qualified forward prefix'
    return report


def offline_analysis(directory, cfg, *, fit_models=True):
    """Separate derived folder; never alter the original manifest or frames."""
    path=directory/('combined.csv' if (directory/'combined.csv').exists() else 'frames.csv')
    manifest=json.loads((directory/'manifest.json').read_text())
    with path.open(newline='') as f: rows=[r for r in csv.DictReader(f) if r.get('encoder_time_s') not in ('',None)]
    output=directory/('offline_model_'+uuid4().hex[:8]); output.mkdir()
    saved=manifest.get('source_configs')
    if saved is not None:
        for name in ('hardware','calibration','control','analysis'): validate_config(name,saved[name])
        cfg=saved
    report=analyze_rows(rows,manifest,cfg,output,fit_models=fit_models)
    report['configuration_provenance']='captured config snapshot' if saved is not None else 'current YAML, not recorded at capture'
    report['source_sha256']=hashlib.sha256(path.read_bytes()).hexdigest()
    report['source_file']=path.name
    report['analysis_config']=cfg['analysis']; report['calibration_config']=cfg['calibration']
    (output/'report.json').write_text(json.dumps(report,indent=2,allow_nan=False)+'\n')
    print('Offline analysis:',output)
    return report


def main(run_class=CombinedRun, experiment=False, *, argv=None, target_choices=None, run_options=None, duty_choices=None, defer_models=False):
    p=argparse.ArgumentParser(description=run_class.__doc__ if experiment else __doc__)
    mode=p.add_mutually_exclusive_group(); mode.add_argument('--preflight',action='store_true'); mode.add_argument('--run',action='store_true'); mode.add_argument('--analyze',type=Path)
    p.add_argument('--bench-qualified',action='store_true',help='Operator confirms independent protection and the original electrical envelope at selected duty/speed'); p.add_argument('--encoder-qualified',action='store_true',help='Physically verified M1 feedback remains connected and operative')
    p.add_argument('--orientation-deg',type=int,choices=(0,30,60,90)); p.add_argument('--target-rpm',type=int,choices=target_choices or ((60,80,100,110,120) if experiment else (60,80,100)),default=100)
    if experiment:
        p.add_argument('--duty-percent',type=int,choices=duty_choices or (3,4,5),default=3,help='Fixed duty for one trial; use only a team-qualified operating point')
    p.add_argument('--output',type=Path,default=Path('results'))
    args=p.parse_args(argv); cfg=configs(); check_envelope(cfg)
    if args.analyze: offline_analysis(args.analyze,cfg); return 0
    if not(args.run or args.preflight): print('PLAN ONLY. No hardware access. --preflight for read-only capture; --run for one trial.'); return 0
    if args.run and not(args.bench_qualified and args.encoder_qualified and args.orientation_deg is not None):
        p.error('Live operation requires actual bench and encoder qualification, and a fixture label')
    if importlib.metadata.version('basicmicro')!='2.0.10': p.error('Expected BasicMicro 2.0.10')
    from basicmicro import Basicmicro
    hw=deepcopy(cfg['hardware']); hw['teensy']['serial_timeout_s']=SENSOR_TIMEOUT_S
    root=args.output/('combined_commissioning_'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'_'+uuid4().hex[:8])
    journal=v3.Journal(root); rc=None; run=None; manifest={}
    def interrupt(signum,frame): raise KeyboardInterrupt(f'signal {signum}')
    signal.signal(signal.SIGTERM,interrupt)
    try:
        journal.log('start',revision=REVISION,configs=cfg,teensy_timeout_s=SENSOR_TIMEOUT_S,operator_orientation_deg=args.orientation_deg,experiment_policy=experiment, fixed_duty_percent=args.duty_percent if experiment else None)
        # Open and verify sensor protocol before opening the motor connection.
        with TeensyInterface(hw) as teensy:
            journal.log('teensy_protocol',replies=teensy.check_protocol(),port=teensy.port)
            rc=Basicmicro(v3.PORT,38400,timeout=.01,retries=2)
            try:
                if not rc.Open(): raise v3.Fault('Could not open motor controller')
                run=run_class(rc,journal,teensy,cfg,orientation=args.orientation_deg,target=args.target_rpm,**({'duty_percent':args.duty_percent} if experiment else {}), **(run_options or {}))
                manifest=run.execute(args.run)
            finally:
                rc.close(); rc=None
    except BaseException as exc:
        manifest.update(outcome='fault',reason=f'{type(exc).__name__}: {exc}',final_idle_verified=False)
        journal.log('outer_fault',error=repr(exc))
    finally:
        if rc is not None:
            try: rc.close()
            except Exception as exc: journal.log('close_failure',error=repr(exc))
        records=run.combined if run else []
        manifest.update(integration_revision='10-fixed-duty-experiment-1' if experiment else REVISION,operator_orientation_deg=args.orientation_deg,
            operator_encoder_qualified=args.encoder_qualified,operator_bench_qualified=args.bench_qualified,
            combined_attempts=len(records),combined_accepted=sum(r['accepted'] for r in records),
            combined_errors=[r['error'] for r in records if r['error']],
            orientation_screen=run.orientation_screen if run else None,teensy_timeout_s=SENSOR_TIMEOUT_S,
            timestamp_semantics='Host transaction midpoints; Teensy device micros not synchronized to Pi clock',
            max_combined_ms=max((r['timing'].get('combined_duration_ms',0) for r in records),default=0),
            max_host_midpoint_skew_ms=max((r['timing'].get('host_midpoint_skew_ms',0) for r in records),default=0),
            source_configs=cfg)
        journal.finish(manifest,run.rows if run else [])
        export_combined(records,run.rows if run else [],root/'combined.csv')
    print(json.dumps({k:v for k,v in manifest.items() if k!='source_configs'},indent=2)); print('Results:',root)
    if not manifest.get('final_idle_verified'): print('IDLE NOT VERIFIED. Use independent stop. Do not rerun automatically.',file=sys.stderr)
    elif manifest.get('fault_latched'): print('FAULT REMAINS LATCHED. Reported stop observed; independent stop and operator review required.',file=sys.stderr)
    elif manifest.get('outcome')=='terminal_reversal_review' and not experiment: print('Terminal reversal requires operator review; no automatic rearm.',file=sys.stderr)
    # Motor and Teensy handles are closed; analysis cannot delay a stop.
    analysis_failed=False
    if experiment and args.run and run is not None:
        try: offline_analysis(root,cfg,fit_models=not defer_models)
        except Exception as exc:
            analysis_failed=True
            print(f'Offline analysis failed (raw capture preserved): {exc}',file=sys.stderr)
    return 0 if manifest.get('outcome') in ('stationary_pass','complete') and manifest.get('final_idle_verified') and not analysis_failed else 1


if __name__=='__main__': raise SystemExit(main())
