# Replay interruption recovery - 10 December 2026

## What changed

Review branch: `codex/replay-interruption-recovery`, based on `46b3c60` (`codex/adversarial-validation`). This branch is stacked on the existing integration review candidate; it is not a blanket approval to merge those parent branches.

Reproduced three failing tests before the fix: cancellation during dispatch leaked the CPU monitor; cancellation during drain left an empty summary; dispatch exceptions skipped cleanup. The driver now keeps its session and output files open until request children and the CPU monitor finish. Cleanup is shielded against repeated caller cancellation. Request completion callbacks account for admitted tasks exactly once, including cancellation before the coroutine starts. Interrupted/failed runs write an invalid summary and replay_stop event, then propagate the original exception or cancellation. Normal SIGINT/SIGTERM bounded draining, request timing calculations, CPU thresholds and scheduling rules are unchanged.

## Files and dependencies

- `replay/driver.py`: lifecycle cleanup and failure accounting.
- `tests/test_replay_recovery.py`: seven regression cases.
- This review, three raw test logs, and the appended `docs/codex_log.md` entry.
- No new dependencies. No changes under `b200/`, `gateway/`, `bench/`, or Person B's code.

## Tests

Full command on both platforms: `python -m pytest -q -ra --tb=short` (Linux uses python3). Windows uses the existing offline uv environment with editable `.[dev]`, aiohttp, prometheus-client, psutil; Linux uses the existing WSL Kali environment/dependency cache.

- Windows: 493 passed, 2 skipped, 3 xfailed in 20.67s.
- Local WSL Linux: 493 passed, 2 skipped, 3 xfailed in 52.88s.
- `python -m pytest tests/test_replay_recovery.py -q --tb=short`: seven cases, repeated 20 times in independent Windows processes; all 140 passed.
- Existing replay tests include signal shutdown, scheduling, shedding and CPU-interval rules.
- New cases cover dispatch cancellation, drain cancellation, dispatch failure, cancellation/exception before request-task execution, repeated cancellation during cleanup, and request-task failure. They check final files, exact request counts, child-task cleanup and signal-handler restoration where applicable.

Full raw outputs: [Windows](replay-recovery-windows-pytest.txt), [Linux](replay-recovery-linux-pytest.txt), [20 repetitions](replay-recovery-repeat-tests.txt).

## Limitations and decisions

The skips are missing native promtool/amtool. The three strict expected failures are previously documented frozen gateway defects, not passes. These are laptop mock tests, not DGX or throughput validation. No hardware benchmark is claimed. Hard process termination, power loss and unwritable storage cannot guarantee final output; cleanup assumes child coroutines cooperate with cancellation. Output line order follows completion callbacks; timestamps are still measured in the request coroutine. Reviewer approval is required before integration; main was not changed.
