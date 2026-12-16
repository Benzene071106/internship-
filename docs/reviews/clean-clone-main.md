# Clean-clone smoke test of main

Date: 16 Dec 2026. Commit: `911e20c` (kaggle kv-scrape: warm-up request before reading /metrics; accept either KV gauge name (#1). Linux, Python 3.13, fresh `git clone` and fresh virtualenv, installed exactly as the README says. Docker 29.9.3 for the compose check.

| Step | Command | Result |
|---|---|---|
| Install | `pip install -e ".[dev,online,stress,tracing]" aiohttp prometheus_client` | succeeded |
| Tests | `python -m pytest -q tests` | 452 passed, 3 skipped, 14 warnings in 27.42s |
| Compose | `docker compose -p ops-preflight-demo -f monitoring/demo/compose.yml config -q` | exit 0 |
| Quickstart | `python -m twinpipe demo` | all 7 stages ran and wrote `runs/demo/report.md`; no errors in the log |

Raw pytest line: `452 passed, 3 skipped, 14 warnings in 27.42s`.

Demo validation lines (CPU mock, invented numbers, pipeline test only):

```
mechanism mech-d868689c9a: held-out error 13.9%
  'baseline': TTFT p95 error 7%, completion error 4%, inside band 100%
  'burst-cap': TTFT p95 error 31%, completion error 7%, inside band 100%
```

Notes
- The burst-cap TTFT p95 prediction error (31%) is larger than the baseline's (7%) on the mock. The mock is not a serving system, so this checks the pipeline, not the model.
- Not tested: the full `docker compose up` stack (config validated only), and Windows. B's clean-clone and Docker runs are still unreported.
