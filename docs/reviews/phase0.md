# Phase 0 review

- T3 G14. `96b4121` changes `b200/loadtest.py`, `b200/night_queue.py`, and `tests/test_b200.py`. A missing measurement renders as an ASCII hyphen and generated CSV and JSON use explicit UTF-8. The new test passed 20 consecutive invocations. On the T3-only branch, pytest reported `1 failed, 125 passed, 1 skipped in 20.73s` before the final string-escaping refinement, with the known main-branch replay timing failure.
- T4 G14. `f038c12` changes `tests/test_replay.py` only. It verifies the 100-request schedule with a virtual clock while exercising the gateway. The timing test passed 50 consecutive invocations.
- Combined review head. `python -m pytest -q`: `126 passed, 1 skipped in 13.98s` on Windows. The skip is promtool. Linux and hardware outcomes remain pending. See the audit and DGX requests.
