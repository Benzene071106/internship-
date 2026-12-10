# Phase 1 edge-case review

This review stacks on T8 and changes tests only. T5 tests missing mechanism fields and strict JSON flag type identity. T6 tests that a rejected audit write consumes no ID and that filters use half-open time bounds. T7 tests that healthy OOD windows cannot clear in-distribution recalibration. T8 tests no arrivals, completions after cutoff, and two synthetic M/D/1 cases in addition to the original check.

The M/D/1 unit-test tolerance is **3% relative error** in mean queue wait. For one FIFO server with deterministic service time s and Poisson arrival rate lambda, the reference is rho*s/[2*(1-rho)], with rho=lambda*s. Simulations discard a fixed warmup, use fixed seeds, and compare directly against the reference. The cases use synthetic service times only.

Seven cases repeated twenty times: `140 passed in 7.32s`. Full Windows suite: `171 passed, 1 skipped in 12.34s`. promtool was unavailable. Live open-loop accuracy and held-out validation remain pending. No benchmark result was generated.
