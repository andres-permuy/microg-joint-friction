# Phase 7 final acquisition validation — 2026-12-09

Source: operator-provided `phase7_combined_20261209T174911Z_97da2378.zip`, terminal log `Pasted text(20261209-175145).txt`, prior GC comparison in `phase7_combined_20261209T094.zip`. The successful recording was stationary and read-only. It retained the strict `timing_misses` outcome; this is not a zero-miss or real-time certificate.

- 11,997 of 12,000 scheduled slots acquired and accepted (99.975%); zero rejected; no export error. ZIP CRC checks, JSONL parsing, CSV row count and slot alignment passed. Sequence 0–11996 continuous, encoder count 4294954471 constant, motor current and PWM zero, controller status 0x03000000 throughout.
- Mean capture 7.817144 ms, P99 9.504279 ms, maximum 12.985454 ms. 64 deadline overruns. All three missed slots (4355–4357) occurred after capture 4354; capture duration 7.364881 ms, capture-end to next capture-start 35.351653 ms, encoder-midpoint gap 42.935499 ms. Exact cause unverified.
- Normal GC enabled; 24 collections (22 generation 0, two generation 1, zero generation 2), longest 0.769820 ms. Peak RSS before/after capture 17,792/19,328 KiB, increase 1.5 MiB. Prior normal GC had 537 collections, four full collections, maximum 68.969447 ms, peak RSS increase 62.25 MiB and 23 missed slots.
- Retain sequential 100 Hz polling; stop dedicated stationary timing optimization. Use individual encoder times, and treat gaps per analysis rules. Powered operation, interlocks, electrical passivity and timing under commands remain unqualified.

## Battery / startup context

Operator reported resuming after a break and installing a fresh fully charged battery; earlier tests used two low-charge batteries. The first resumed run `phase7_combined_20261209T174313Z_002e2b67` rejected its first frame (status 0x23070000, reported bus 24.2 V). A subsequent read-only controller check returned 100/100 frames, first/last status 0x03000000 and unchanged count. Final combined run bus 24.1–24.2 V. No sustained overvoltage observed; startup transient is a hypothesis, not a confirmed root cause. Preserve failed run; do not relax controller guards. Verify electrical protection prior to actuation, including startup transients and regenerative bus behavior.
