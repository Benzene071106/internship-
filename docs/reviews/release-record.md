# Release record

- **Tested commit:** `c28e144be7076d0322d77771aec1a43ef0daa88a` on `main` (17 Dec 2026). This record is added in a later commit that changes only documentation.
- **Method:** fresh clone, new Python 3.13 virtual environment, the README install line `pip install -e ".[dev,online,stress,tracing]" aiohttp prometheus_client`.
- **Tests:** `python -m pytest -q tests` gave 476 passed, 3 skipped. Raw output: [release-pytest.txt](release-pytest.txt).
- **Results numbers:** `python scripts/check_results_numbers.py` printed "Verified 97 cited numbers in docs/RESULTS.md against Git HEAD."
- **CI on GitHub:** the five workflows (Ubuntu and Windows tests, Prometheus rules, ops import check, F2 pre-flight gate) all passed on the tested commit (5/5 success).
- **Evidence added on 17 Dec:** one DGX B200 fairness session ([evidence](../evidence/dgx_fairness.md)). Later launches that day produced no result: two were refused by GPU memory checks (other jobs held 3.1 to 12.8 GB), and two passed the gate but failed to start vLLM because its virtual environment was not active. The launcher now refuses before any GPU sample when `vllm` is not on PATH.
- **Stress review on 17 Dec:** five findings fixed with regression tests (gateway label cardinality, corrupt-log restore, budget overshoot; notifier batch handling; report scripts on partial logs). [Stress review](stress-2026-12-17.md)
- **Not run here:** `docker compose up` (the review workspace could not pull images); `docker compose config` passed in the earlier [clean-clone record](clean-clone-main.md).
- **Owner decisions:** project license is MIT. On 17 Dec 2026 the Grafana Cloud portal showed no read or export token; only the `dgx-remote-write` (metrics:write) policy remains, kept for live streaming.
