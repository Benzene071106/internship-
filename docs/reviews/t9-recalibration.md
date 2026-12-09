# T9 recalibration review

- G11 and G15: mock drift creates an exclusive proposal file with integer concurrency targets inside the specified knee band. A recorded approver is required before fitting. Timeouts and live or sweep mechanism mismatches reject the attempt. Every transition is stored in the versioned SQLite audit.
- Shadow compares the incumbent and candidate on the same caller-supplied latest window using TTFT p95 absolute percentage error. The candidate must improve median error by the configured absolute margin and must not increase median knee error for any affected shape. Missing affected-knee evidence rejects the candidate.
- Promotion advances the model revision ID. The configuration fingerprint is invariant for a refit under the same serving configuration. The review decision and reason are recorded in DECISIONS.md.
- Files: `twinloop/recalibrate.py`, `tests/test_twinloop_recalibrate.py`, this review, DECISIONS.md and the Codex log.
- Local Windows `python -m pytest -q`: `175 passed, 1 skipped in 12.63s`. The 11 synthetic workflow cases each ran 20 times: `220 passed in 7.39s`. The skip is promtool.
- The caller provides the latest independent shadow window and verified sweep provenance, and polls approval/data timeouts. The workflow is in-process with persistent audit records. No DGX execution, scheduler integration, live promotion or Linux verification.
