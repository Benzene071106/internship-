# Watchdog capture hardening

## Behavior

A receiver can leave an incomplete UTF-8 character in the final JSONL record while it appends a receipt. Text-mode iteration could decode that suffix before yielding the preceding complete receipt, causing a spurious read-failure alert. The checker now finds newline-terminated records before decoding UTF-8. A completed malformed record still returns the existing read-failure alert.

G13 coverage is local to capture parsing. The Watchdog routing, staleness timeout and live receiver remain unchanged. This branch is based on the adversarial integration review at `46b3c60`. The two changed implementation files are `monitoring/heartbeat_checker.py` and `tests/test_monitoring_reliability.py`. There are no new dependencies.

## Verification

- Before the fix, `python -m pytest -q tests/test_monitoring_reliability.py -k partial_utf8` reported `1 failed, 12 deselected in 0.54s` and returned `Watchdog capture could not be read` for a fresh receipt followed by a partial record.
- After the fix, the same command passed in 20 consecutive Windows processes. Final output was `1 passed, 12 deselected in 0.06s`.
- Windows `python -m pytest -q -ra --tb=short` reported `487 passed, 2 skipped, 3 xfailed in 37.85s`. The skips were promtool and amtool. The expected failures were the three frozen gateway defects.
- A dependency-free Python check in local WSL verified a complete CRLF receipt survives a partial UTF-8 tail, and the checker flags that tail once it is newline-terminated. The local WSL environment lacked pytest, so Linux full-suite evidence is pending.

Review the Watchdog commit independently of the integration branch's other pending changes. Live receiver and native validator evidence remain pending.
