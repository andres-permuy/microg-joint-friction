#!/usr/bin/env python3
"""Bounded live sensor protocol check; no motor commands and no flashing."""
import argparse
import math
import time
import serial
from teensy_template import BAUD_RATE, TIMEOUT, find_teensy, send_command


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--port')
    args = p.parse_args()
    port = args.port or find_teensy()
    print('Teensy:', port)
    with serial.Serial(port, BAUD_RATE, timeout=TIMEOUT,
                       write_timeout=TIMEOUT, exclusive=True) as device:
        time.sleep(1)
        device.reset_input_buffer()
        for cmd, expected in [('PING', 'PONG'), ('STATUS', 'TEENSY_OK'),
                              ('IMU_STATUS', 'IMU_OK')]:
            result = send_command(device, cmd)
            print(f'{cmd} -> {result}')
            if result != expected:
                raise RuntimeError(f'{cmd}: expected {expected}; received {result!r}')
        previous = None
        for _ in range(5):
            fields = send_command(device, 'SAMPLE').split(',')
            if len(fields) != 14:
                raise RuntimeError(f'SAMPLE: expected 14 fields, got {fields!r}')
            v = list(map(int, fields))
            if v[2] != 1 or not 0 < v[9] < 4095:
                raise RuntimeError(f'Invalid IMU or A0 reading: {v}')
            if not all(-32768 <= n <= 32767 for n in v[3:9]):
                raise RuntimeError(f'IMU raw counts out of range: {v}')
            if previous is not None and ((v[0] - previous[0]) % 2**32 != 1 or
                                         (v[1] - previous[1]) % 2**32 == 0):
                raise RuntimeError('Sample sequence or timestamp did not advance normally')
            previous = v
            accel = [x * 0.000061 for x in v[6:9]]
            print(f'seq={v[0]} t_us={v[1]} | accel_g={accel} | '
                  f'|a|={math.sqrt(sum(x*x for x in accel)):.3f} g | '
                  f'gyro_deg_s={[round(x*0.00875, 3) for x in v[3:6]]} | A0={v[9]}')
            time.sleep(0.2)
    print('Sensor protocol PASS (not a calibration or freshness test).')


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, ValueError, serial.SerialException) as exc:
        raise SystemExit(f'Sensor check FAILED: {exc}') from None
