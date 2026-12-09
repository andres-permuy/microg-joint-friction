#!/usr/bin/env python3
"""Measure idle RoboClaw USB polling capacity; no motor commands or setting writes."""
import argparse
import math
import statistics
import time
from collections import defaultdict
from basicmicro import Basicmicro

PORT = '/dev/serial/by-id/usb-Basicmicro_Inc._USB_Roboclaw_2x7A-if00'
METHODS = ('ReadEncM1', 'ReadSpeedM1', 'ReadPWMs', 'ReadCurrents',
           'ReadMainBatteryVoltage', 'ReadError')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--port', default=PORT)
    p.add_argument('--frames', type=int, default=1000)
    args = p.parse_args()
    if not 1 <= args.frames <= 10000:
        p.error('--frames must be 1–10000')
    rc = Basicmicro(args.port, 38400)
    if not rc.Open():
        raise SystemExit('Could not open RoboClaw')
    latencies = defaultdict(list)
    completed = 0
    frames = []
    start = time.perf_counter()
    try:
        for _ in range(args.frames):
            frame_start = time.perf_counter()
            readings = {}
            for name in METHODS:
                t = time.perf_counter()
                reply = getattr(rc, name)(128)
                latencies[name].append((time.perf_counter()-t)*1000)
                if not reply or not reply[0]:
                    raise RuntimeError(f'{name} failed: {reply!r}')
                readings[name] = reply[1:]
            if (readings['ReadError'][0] != 0x03000000 or
                    any(readings['ReadPWMs']) or any(abs(i) > 5 for i in readings['ReadCurrents']) or
                    readings['ReadSpeedM1'][0] != 0 or
                    not 217 <= readings['ReadMainBatteryVoltage'][0] <= 244):
                raise RuntimeError(f'Unexpected idle telemetry: {readings}')
            completed += 1
            frames.append((time.perf_counter()-frame_start)*1000)
    finally:
        elapsed = time.perf_counter()-start
        rc.close()
        print(f'Completed {completed}/{args.frames} frames | {elapsed:.3f} s | '
              f'{completed/elapsed:.2f} frames/s | {sum(map(len, latencies.values()))} attempted SDK calls')
        for name, values in [*latencies.items(), ('Full frame', frames)]:
            if values:
                ordered = sorted(values)
                p99 = ordered[math.ceil(.99*len(ordered))-1]
                print(f'{name:25s} n={len(values):5d} mean={statistics.mean(values):7.3f} ms '
                      f'p99={p99:7.3f} ms max={max(values):7.3f} ms')
    print('PASS: idle communication only; not a motor-on or sensor-bandwidth test.')


if __name__ == '__main__':
    try:
        main()
    except RuntimeError as exc:
        raise SystemExit(f'Benchmark FAILED: {exc}') from None
