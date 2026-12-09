# T16 measurement-invariance review

Baseline: `c999da3`. The original T16 placed process-name reads in the sampler and NVML peer reads between measurement and drain. This revision removes both paths.

| Requirement | Evidence |
|---|---|
| No extra in-window measurement work | The request worker, sampler, existing metrics fetches, window clocks and drain are unchanged from `c999da3`. `b200/loadtest.py:410` and `b200/loadtest.py:459`. At `b200/loadtest.py:595-596`, after that level's last request has drained or been cancelled, T16 retains two references to the already-collected snapshots. It adds no fetch, syscall, file read or lock. |
| Capture only at run boundaries and surface failures | `b200/loadtest.py:713-716` captures before opening the client session or creating sampler/worker tasks. At `b200/loadtest.py:759-765`, it waits for the sampler and leaves the session before the after-capture and enrichment. `b200/run_evidence.py:168-180` and `b200/run_evidence.py:226-236` convert capture or enrichment failures to evidence flags. EngineCore CPU and peer memory now describe run boundaries, not per-level instrumentation. |
| Existing fields serialize byte-identically | `tests/test_run_evidence.py:96-112` runs the original c999da3 summary encoder and the additive writer on the same fixture. It compares the projected bytes, preserving field names, order, values, encoder options and units. It asserts the exact addition keys. The point is from the first row of `1315810:results/sweep/points_p256_o64_summary.json` with current run-label fields attached; counter fixtures use synthetic values. |
| Bounded evidence capture | The Git command and each isolated evidence subprocess have five-second timeouts at `b200/run_evidence.py:79-84` and `b200/run_evidence.py:168-180`. Log, process and NVML reads occur only inside the latter worker. No evidence call introduces a timeout in the timed path. |

`tests/test_run_evidence.py:115` checks capture ordering across two mocked levels and verifies a worker timeout leaves the run successful. Full Windows pytest: `149 passed, 1 skipped in 12.17s`. This establishes code-path and serialization invariance; it does not prove identical physical GPU timings across runs. The freeze remains in effect.
