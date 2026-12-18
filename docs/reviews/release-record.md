# Release record

- **Tested commit:** `d20c6dd920d0d0f1b74316678e9942cb56261e01` on `main` (17 Dec 2026). This record is added in a later commit that changes only documentation.
- **Method:** fresh clone, new Python 3.13 virtual environment, the README install line `pip install -e ".[dev,online,stress,tracing]" aiohttp prometheus_client`.
- **Tests:** `python -m pytest -q tests` gave 481 passed, 3 skipped. Raw output: [release-pytest.txt](release-pytest.txt).
- **Results numbers:** `python scripts/check_results_numbers.py` printed "Verified 97 cited numbers in docs/RESULTS.md against Git HEAD."
- **CI on GitHub:** the five workflows (Ubuntu and Windows tests, Prometheus rules, ops import check, F2 pre-flight gate) all passed on the tested commit (5/5 success).
- **Evidence added on 17 Dec:** one DGX B200 fairness session ([evidence](../evidence/dgx_fairness.md)). Later launches that day produced no result: two were refused by GPU memory checks (other jobs held 3.1 to 12.8 GB), and two passed the gate but failed to start vLLM because its virtual environment was not active. The launcher now refuses before any GPU sample when `vllm` is not on PATH.
- **Evidence added on 18 Dec:** three more DGX B200 fairness launches with distinct prompts at floods 100, 150 and 300 ([evidence](../evidence/dgx_fairness_distinct.md)), merged as #153 and #154 with CI 5/5 each. `python scripts/check_results_numbers.py` then verified 106 cited numbers. Only documentation and evidence files changed after the tested commit, so the test counts above are unchanged. A local rerun in a different environment gave 475 passed, 4 skipped.
- **Stress review on 17 Dec:** five findings fixed with regression tests (gateway label cardinality, corrupt-log restore, budget overshoot; notifier batch handling; report scripts on partial logs). [Stress review](stress-2026-12-17.md)
- **Grafana Cloud on 17 Dec:** the Ops | Fleet dashboard was republished by the four pillars with live DGX data only, and seven DGX alert rules were created (all Normal at publication). [DGX monitoring](../../monitoring/dgx/README.md)
- **Not run here:** `docker compose up` (the review workspace could not pull images); `docker compose config` passed in the earlier [clean-clone record](clean-clone-main.md).
- **Owner decisions:** project license is MIT. On 17 Dec 2026 the Grafana Cloud portal showed no read or export token; only the `dgx-remote-write` (metrics:write) policy remains, kept for live streaming.
