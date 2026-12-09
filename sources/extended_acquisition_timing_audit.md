# Phase 7 extended acquisition timing audit

Date: 2026-12-09. Source: `phase7_combined_20261209T09.zip` (operator-provided raw JSONL, CSV and manifests). Archive CRC check passed. This audit is stationary and read-only; no powered-motion qualification is implied.

## Measurements

| Rate / duration | Acquired / scheduled | Missed | Deadline overruns | Mean / P99 / max capture latency (ms) |
|---|---:|---:|---:|---|
| 50 Hz / 10 s | 500/500 | 0 | 0 | 9.906 / 13.082 / 13.992 |
| 100 Hz / 30 s | 2998/3000 | 2 | 38 | 7.906 / 9.915 / 38.944 |
| 100 Hz / 120 s | 11983/12000 | 17 | 65 | 7.810 / 9.425 / 76.155 |
| 80 Hz / 120 s | 9591/9600 | 9 | 3 | 8.341 / 9.654 / 65.168 |

All 25,072 frames accepted. Within each run the raw encoder value was constant, all controller status values were 0x03000000, and the Teensy request sequence progressed by one modulo 2^32. CSV and JSONL row counts agree. The extended maximum encoder midpoint intervals were 76.336 ms (100 Hz) and 65.237 ms (80 Hz). These are host timing proxies, not physical sampling timestamps.

## Localization of missed slots

The table uses zero-based acquired-record index (not scheduled slot). Intermediate time is `(teensy_raw.host_start_ns - motor_raw.host_end_ns)/1e6`. The motor and Teensy transaction durations are their respective host end minus start timestamps. The missed slot count is the next record's slot minus the current record's slot minus one.

| Run | Index | Scheduled slot | Motor ms | Intermediate ms | Teensy ms | Capture ms | Missed slots |
|---|---:|---:|---:|---:|---:|---:|---:|
| 100 Hz short | 2026 | 2026 | 2.549 | 32.017 | 4.158 | 38.944 | 2 |
| 100 Hz extended | 2026 | 2026 | 2.674 | 32.127 | 4.083 | 39.100 | 2 |
| 100 Hz extended | 5068 | 5070 | 2.303 | 45.138 | 4.049 | 51.727 | 4 |
| 100 Hz extended | 8110 | 8116 | 2.734 | 57.706 | 4.090 | 64.767 | 5 |
| 100 Hz extended | 11152 | 11163 | 2.457 | 69.440 | 4.035 | 76.155 | 6 |
| 80 Hz extended | 2026 | 2026 | 2.606 | 31.515 | 4.158 | 38.537 | 2 |
| 80 Hz extended | 5068 | 5070 | 2.517 | 47.337 | 4.226 | 54.321 | 3 |
| 80 Hz extended | 8110 | 8115 | 2.437 | 58.339 | 4.115 | 65.168 | 4 |

All extended missed slots are accounted for by these events. The indices repeat at an exact interval of 3042 acquired frames, while pause duration grows. This favors an allocation/retained-object-related mechanism rather than a purely time-based OS interruption or slow USB response. `check_combined.py` retains nested record dictionaries in `records` throughout capture in addition to writing JSONL. Python cyclic garbage collection is a leading hypothesis, not yet directly confirmed. See Python 3.12 `gc` documentation: https://docs.python.org/3.12/library/gc.html.

## Controlled follow-up

Updated `src/tests/check_combined.py` adds `--gc-mode normal|paused`, default normal. Both modes trace collector start/stop using monotonic time and preserve raw events, collection generation, durations, capture-window overlaps and peak process RSS in the manifest. Paused mode temporarily disables automatic cyclic collection only during the existing bounded read-only acquisition, restoring the initial state in `finally`. Reference counting remains enabled. No hardware or control settings are changed. Both modes keep identical recording behavior to isolate the variable; tracing itself adds small overhead and may shift collection indices. Peak RSS is a process lifetime high-water mark, not current heap size. Four additional offline tests passed (120 total in reconstructed stack).

Run normal and paused 100 Hz / 120 s benchmarks under comparable stationary conditions. Check whether the long GC events overlap the timing spikes and whether pausing removes them. Preserve all raw data and original acceptance criteria. No guarantee of zero misses or deterministic timing is made. If confirmed, prefer streaming raw records to disk with post-run reload for the permanent implementation rather than indefinitely disabling collection. Retain actual timestamps and explicit gap handling in Phase 8 regardless of the result. Physical transport, guarding, independent isolation, regenerative clamp qualification and electrical passivity remain outstanding.
