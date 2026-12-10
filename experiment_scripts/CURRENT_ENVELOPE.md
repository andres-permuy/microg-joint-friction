# Research current-envelope update

This patch changes no controller settings, hardware configuration, qualified plan, or existing recording. The default negative reported-current cutoff remains -0.99 A; research plans may explicitly select a team-qualified floor from -1.78 to -0.99 A in 0.01 A increments. The upper reported-current cutoff is +1.78 A.

After actual electrical review, add `min_reported_current_a` and `current_limit_reference` to the existing qualified plan's `envelope`. The reference must document the review of motor, supply, boost converter, braking clamp, current telemetry and independent stop; a nonempty string is not physical verification. No value in this software establishes hardware safety. The original controller setting readback, voltage limits, idle tolerance, PWM, temperature, speed, communications, and fault latch remain unchanged. Current is signed uncalibrated controller telemetry, not verified armature or bus regeneration current.

`python -m unittest src.tests.test_research_matrix -v` (14 methods); full suite 210 methods passed offline.

Do not resume a faulted campaign automatically. Review the fault and independently confirm standstill before an operator-authorized pilot. The changed plan has a different hash, so use a fresh campaign with the updated plan.
