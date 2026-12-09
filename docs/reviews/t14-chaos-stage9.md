# T14 Stage 9 ground-truth harness

Run `python -m eval.chaos --help` from the reviewed checkout. All three faults default to a plan. A real fault requires the human operator to pass `--i-am-sure`. Each invocation reserves a new CSV with the T10 ground-truth columns and Unix wall timestamps.

- `record-server` records a vLLM serve PID that the operator started. `server-stop` rechecks PID, UID, start time and boot identity before signaling through a Linux pidfd. It records the end after the operator verifies recovery and acknowledges it. No restart is launched.
- `burst` multiplies the fit replay compression for one named group and uses only the loopback gateway. It records the valid dispatch window, excluding the final drain.
- `disk-fill` really allocates disk space in a temporary directory under an operator-supplied local `/tmp` scratch directory, capped at 2 GB with a free-space reserve. Cleanup runs when the action exits. Failed or interrupted injections can leave a header-only truth CSV. Raw replay outputs retain evidence of an invalid burst.
- Files: `eval/chaos/__init__.py`, `eval/chaos/__main__.py`, `eval/chaos/actions.py`, and `tests/test_chaos_stage9.py`. Branch stacks on T10 for the scorer contract test.
- G12/G14/G15 synthetic evidence. Eight mock cases repeated 20 times: `160 passed in 0.87s`. Full Windows suite: `157 passed, 1 skipped in 11.29s`. No signal was delivered, no real disk allocation or replay was run, and no DGX process was accessed. Linux pidfd and filesystem behavior remain unverified on the DGX.
