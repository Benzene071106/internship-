# Adversarial laptop validation - 10 December 2026

## Result and scope

Ten distinct defects or robustness gaps reproduced. Seven fixed in commit `2a5fb09`; three gateway defects remain open under the user's runtime freeze. This branch is **not defect-free or queue-ready**. No DGX access, GPU runs, held-out traffic, new dependencies or changed benchmark thresholds. No hardware performance result is claimed.

Review branch: `codex/adversarial-validation`. Integration baseline `5002e686f3dddd04698b1cbea0239efa68908a56` assembles:

- `a6027d9` F1 candidate and prerequisite four-group alert tests.
- `origin/codex/linux-handoff-validation` through merge `782c905`, including unmerged T7-T15 review components.
- `origin/codex/queue-candidate-burstgpt` through merge `5002e68`, including reviewed-but-unmerged C3/T16 queue/evidence changes.

Main remains `c08787e`. This is an integration review branch, not blanket approval of its ancestor branches. Review the 394-line fix/test commit separately; do not merge the whole stack without Harshit's approval. Frozen runtime files in b200/, gateway/ and bench/ are byte-identical to `origin/codex/queue-candidate-burstgpt`. Only tests targeting gateway were added.

## Confirmed findings

| ID | Severity / affected area | Reproduction before fix | Status |
|---|---|---|---|
| R-01 | High: replay capacity baseline | A valid=True row with invalid_reason=not drained supplied 900 req/s instead of the eligible 10 req/s | Fixed: invalid reasons excluded |
| R-02 | High: replay capacity baseline | An open-loop row supplied 900 req/s as closed-loop capacity | Fixed: explicit non-closed-loop rows excluded; legacy missing mode remains accepted |
| R-03 | High: replay validity | A cancelled request after drain timeout left valid=True | Fixed: timeout is an explicit invalid reason; cancellation still accounted |
| R-04 | Medium: direct replay API | Zero, negative, NaN and infinite duration reached dispatch and created output files | Fixed: validation before any output/network setup; also reject duplicate/negative IDs, unordered/out-of-window/nonfinite schedules and fractional inflight limits |
| R-05 | High: drift recovery | A coverage alarm cleared after two accurate points lacking the required prediction intervals | Fixed: incomplete required evidence cannot advance recovery; failure evidence still triggers |
| R-06 | High: recalibration | A candidate with 100% median error replaced one with 200% error because relative improvement was sufficient | Fixed: candidate must also satisfy the existing 30% median APE gate |
| R-07 | Medium: goodput | One production request and one probe counted as two good requests/s | Fixed: probe=1 rows excluded before window/group aggregation |
| GW-01 | Low: aggregation API robustness | Calling Completion.response twice with tool calls raises TypeError because the first call mutates internal state | OPEN: gateway frozen. Current proxy calls this method once; this is a reuse/idempotence gap |
| GW-02 | Low: SSE compatibility | CR-only line endings produce no parsed event | OPEN: gateway frozen. LF/CRLF fragmentation passes; no claim that current vLLM emits CR-only SSE |
| GW-03 | Medium: false success | Upstream emits only [DONE], without a completion, and the streaming request is logged status=ok | OPEN: gateway frozen; corrupt upstream response can inflate success counts |

The first directed run produced `12 failed in 0.95s` (the invalid-duration issue had four cases). A later probe-isolation check produced `1 failed, 15 passed in 0.78s`. These were assertion failures, not hypothetical code-review concerns.

## Stress coverage

New tests are bounded and reproducible, with no latency-performance pass marks:

- 100 seeded byte-fragmentation cases for Unicode SSE, CRLF delimiters, keepalives and DONE events.
- 128 simultaneous loopback requests in each response mode (256 total): 503 responses, four group labels, probe labels, trace identity, exact counters, histogram exclusion for errors and final zero inflight gauge.
- 32 midstream disconnects: each request logged exactly once and inflight returned to zero.
- Eight simultaneous SQLite writers, 50 records each: 400 distinct durable rows, rejected NaN/infinite payloads, SQL-filter injection treated as data, append-only DELETE protection, SQLite integrity check.
- 50 random small alert graphs compared with an independent exhaustive maximum-matching oracle.
- 60 simulator cases (20 seeds x 3 capacity limits) compared with an independent per-request remaining-work simulator, including FIFO queue waits and completions within the window. This is synthetic correctness testing, not DGX validation.
- Sixteen focused regressions cover the seven fixes and related malformed scheduler inputs.
- Existing full-suite tests cover queue/publishing failure policy, identity checks, GPU mocks, F1 leakage/exclusions, loader verification, monitoring, chaos dry-run safety, and the fixed 3% synthetic M/D/1 check.

Network tests bind only 127.0.0.1 on ephemeral ports. Timeouts bound test hangs and are not latency benchmarks. Database/CSV fixtures use pytest temporary directories. No real injection, disk fill, GPU process kill, remote publish or fault against the DGX was performed.

## Tests and raw output

Baseline before adding adversarial tests: `256 passed, 2 skipped in 23.16s` on Windows.

New regression/stress suite: **230 passed per run x20 = 4,600 passes**, no failures observed. Complete output: [20-run log](adversarial-repeat-tests.txt).

Full Windows suite: **486 passed, 2 skipped, 3 xfailed in 19.83s**. [Raw output](adversarial-windows-pytest.txt).

Full local WSL Linux suite: **486 passed, 2 skipped, 3 xfailed in 57.19s**. [Raw output](adversarial-linux-pytest.txt). No remote machine was contacted.

The three expected failures are strict and narrowed to the reproduced exception class; they are not counted as passes. An unexpected pass fails the suite so the marker must be removed when a fix lands. The unmasked reproduction still yields **3 failed in 0.47s**, saved in [raw gateway failures](adversarial-frozen-reproductions.txt).

Commands (use the project's existing Python dependencies):

```text
python -m pytest -q -ra --tb=short
python -m pytest tests/test_adversarial_regressions.py tests/test_adversarial_stress.py -q
python -m pytest tests/test_frozen_gateway_findings.py --runxfail -q --tb=short
```

The last command intentionally exits 1 until the gateway fixes are approved. Windows used isolated uv Python 3.12 with the existing editable dev dependencies, aiohttp, prometheus-client and psutil. The two native validation checks are skipped because promtool/amtool are unavailable; skipped is not validated.

## Files changed in this task

Runtime fixes: `replay/plan.py`, `replay/driver.py`, `twinloop/drift.py`, `twinloop/recalibrate.py`, `eval/goodput.py` (32 added lines, 5 removed).

Tests: `tests/test_adversarial_regressions.py`, `tests/test_adversarial_stress.py`, `tests/test_frozen_gateway_findings.py`. Evidence: this review and the adjoining raw test logs. Existing runtime files under b200/, gateway/ and bench/ have no new edits.

## Limitations and decisions needed

- This is a bounded adversarial campaign, not an exhaustive proof, an overnight soak, or a production-load performance benchmark. It cannot establish GPU stability, clean-neighbour conditions, NFS behaviour, or resilience to container restarts.
- The three gateway issues require Harshit's explicit freeze release before runtime fixes. The most operationally relevant is GW-03's false success; GW-01/02 are compatibility/reuse gaps.
- F1's previously reported 43.16% TTFT median APE still fails the 30% gate. More passing software tests do not resolve that modeling failure or demonstrate prediction-interval coverage.
- Recalibration now enforces the fixed median-error gate, but independent real shadow data, interval coverage and live model integration are still prerequisites for production use.
- Legacy capacity CSVs with no load_mode are still interpreted as closed-loop for compatibility; sources should record mode explicitly.
- No changes are merged to main. This assembled branch contains earlier unmerged work; approval must cover those dependencies or cherry-pick the appropriate commits onto approved bases.
