# Phase 7B/7C — Combined acquisition timing investigation

Date: 2026-12-09

## Evidence

Source archive: `phase7_combined_20261209T094.zip`. Both JSONL recordings were parsed; ZIP CRC check passed. All 23,976 acquired frames were accepted, and the encoder was unchanged within each run. All recorded controller status words were `0x03000000`.

| Metric | Normal GC (`phase7_combined_20261209T094025Z_8e85ad92`) | Paused GC (`phase7_combined_20261209T094300Z_22a3bcd3`) |
|---|---:|---:|
| Requested frequency | 100 Hz | 100 Hz |
| Requested duration | 120 s | 120 s |
| Scheduled slots | 12000 | 12000 |
| Acquired | 11977 | 11999 |
| Missed | 23 | 1 |
| Mean capture latency (ms) | 7.911087 | 7.752873 |
| Maximum capture latency (ms) | 77.178615 | 11.902127 |
| Deadline overruns | 93 | 72 |
| Automatic GC events | 537 | 0 |
| Peak RSS before/after capture (KiB) | 17880 / 81624 | 17884 / 82140 |

The four generation-2 events all overlapped capture windows. All reported zero collected objects.

| Slot | GC duration (ms) | Capture duration (ms) | Missed following slots |
|---:|---:|---:|---:|
| 1998 | 30.494521 | 37.823 | 2 |
| 5045 | 44.984074 | 52.128 | 4 |
| 8091 | 58.475804 | 65.476 | 5 |
| 11141 | 68.969447 | 77.179 | 6 |

Seventeen of 23 missed slots immediately followed these events. The remaining six occurred across gaps 3311–3315, 8523–8526 and 8526–8528. The single paused-GC gap occurred between slots 6529 and 6531; slot 6529 capture duration was 6.780 ms, and the time from that capture end to the next capture start was 20.659 ms. The latter interval includes logging, scheduling and other host work. Its exact cause is not established.

## Implementation decision

Retain sequential 100 Hz polling and normal garbage collection. Replace the diagnostic's growing list of nested acquisition records with buffered JSONL writes; reconstruct the list only after acquisition and device closure, then compute the same statistics and export CSV. Keep the GC instrumentation and optional paused diagnostic mode for comparison. The manifest identifies the new recording strategy as `stream_jsonl_then_reload`. No hardware interfaces, thresholds, or configuration are changed. Raw JSONL remains the authoritative record; corrupted lines and mismatched persisted counts cause explicit export failure. Normal operator interruption preserves completed writes. Buffered writes are not a guarantee of durability on sudden power loss. Memory still grows during post-processing and the small GC event log still grows during capture.

Offline regression: 124 tests passed (120 existing plus 4 stream-recording tests), using assembled delivered sources and mocked hardware. The new diagnostic's on-Pi timing is not yet validated.

## Acceptance and limitations

Run a final 120 s stationary benchmark with `--gc-mode normal`. Preserve strict existing diagnostic pass/fail classification. Examine actual timestamp gaps, collection events and rejected frames; no claim of hard real-time or moving-hardware safety. A small residual host delay does not block offline friction-model development; no interpolation or silent dropping of timing gaps is permitted in scientific analysis. Final acceptable coastdown timing limits must be justified with actual trajectories. Independent stopping, electrical passivity, mechanical containment and speed envelope remain outstanding. Physical motion remains disabled.
