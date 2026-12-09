# Phase 7 — Combined acquisition audit (2026-12-09)

## Inputs and scope

- User-provided `results.zip`, SHA-256 `ecf1d50e191de2267af9a0b8617fdcbeadbd695cb32b46281dfb3f90565bae59`.
- Archive CRC check passed; all 28 manifests and 35,499 JSONL records across 24 files parsed. Manifest outcomes: 20 pass, four fail, two timing_misses and two historical replay manifests without a top-level outcome. Both Phase 7 CSV files matched their JSONL row counts and slot indices. This is a structural audit and targeted timing analysis, not a recalibration of every earlier experiment.
- The Pi reported 116/116 unit tests passing. Phase 7 capture was read-only and stationary.

## Combined benchmarks

| Metric | 50 Hz, 10 s | 100 Hz, 30 s |
|---|---:|---:|
| Accepted / scheduled | 500 / 500 | 2998 / 3000 |
| Rejected | 0 | 0 |
| Missed slots | 0 | 2 |
| Capture deadline overruns | 0 | 38 |
| Mean capture latency, ms | 9.906 | 7.906 |
| P99 capture latency, ms (nearest rank) | 13.082 | 9.915 |
| Maximum capture latency, ms | 13.992 | 38.944 |
| Mean motor transaction duration, ms | 2.720 | 2.586 |
| Mean Teensy transaction duration, ms | 6.498 | 4.833 |
| Mean host midpoint skew, ms | 5.992 | 4.948 |
| Maximum encoder midpoint interval, ms | 21.018 | 39.128 |
| Effective host rate, Hz | 49.999 | 99.933 |
| Identical adjacent IMU raw pairs | 0 / 499 | 5 / 2997 |
| Mean estimated surface temperature, C | 30.228 | 30.235 |
| Surface temperature sample SD, C | 0.118 | 0.119 |
| Estimated relative fixture angle, deg | 0.0331 | 0.0366 |

Source directories: `results/phase7_combined_20261209T091655Z_3a9d0aad/` and `results/phase7_combined_20261209T091712Z_ae448b24/`. Timing derived from raw monotonic nanosecond timestamps; temperature and orientation from existing conversion code. Encoder count unchanged at 4294951177 throughout both runs; all status values 0x03000000, both reported currents and PWMs zero, bus range 24.2–24.3 V. Neither encoder scale nor surface temperature has absolute calibration. Identical raw IMU readings are not proof of stale samples; consecutive Teensy request sequence values do not establish physical sample freshness.

## Localization of the missed slots

At zero-based scheduled slot 2026 of the 100 Hz run (20.26 s from scheduled start), capture latency was 38.944182 ms. Motor read duration was 2.549178 ms; the interval between the end of the motor read and the start of the Teensy read was 32.017498 ms; the Teensy read lasted 4.157747 ms; time from Teensy read completion to capture completion was 0.215666 ms. The remaining approximately 0.004 ms preceded the motor read. The normal mean inter-device interval was 0.219 ms.

Slots 2027 and 2028 were absent, and slot 2029 started 9.224645 ms after its scheduled time. The encoder midpoint interval reached 39.128107 ms; Teensy sequence remained continuous (500 through 3497). The exceptional delay occurred outside the timed USB requests, in the interval containing motor validation/conversion and ordinary host execution. OS scheduling, garbage collection or other host activity are possible explanations, not established causes. Neither a USB timeout nor an encoder motion event was recorded. The summary's deadline-overrun counter covers capture, not the subsequent JSON serialization/write.

## Earlier-run checks

Earlier manifests reproduce the known 200 Hz IMU timing miss and 39.489% identical adjacent raw fraction, four independent latch checks (0.202, 31.394, 61.351, 91.347 degrees), nominal thermistor baseline (30.274 C, SD 0.097 C), and successful 3000-frame idle motor recording. Retained failures include two USB open failures and initial controller status rejections 0x23070000 and 0x63060000. Later stationary diagnostics succeeded; cause of earlier flags not established. No reason found to repeat completed offline stages.

## Decision and next check

Keep sequential polling and the original 100 Hz target for now; no changes to controller, firmware, limits or motion authorization. 50 Hz stationary benchmark passed; 100 Hz is functionally demonstrated but missed the strict zero-missed-slot timing criterion. Repeat the stationary 100 Hz benchmark for 120 s; if timing misses recur, compare a 120 s run at 80 Hz. Evaluate actual encoder timestamp gaps and overruns, not just mean frequency. A lower polling rate is a fallback, not a guarantee of adequate low-speed coastdown coverage. Do not delete failed runs or fabricate missing frames. Future analysis must use actual encoder times.

Exact host-delay cause, hardware sample synchronization, powered acquisition, physical CPR/direction verification, flywheel qualification, clamp operation, electrically passive coastdown and independent current/inertia calibration remain outstanding. No physical actuation is authorized by this audit.
