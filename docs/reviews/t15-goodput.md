# T15 goodput review

- G7: the scorer counts successful starts in a single measurement window that meet both configured TTFT and ITL limits. It reports qualifying requests per window second and marks partial group coverage. Requests with missing latency or a failed status do not qualify.
- `python -m eval.goodput --requests points_requests.csv --duration-s 120 --concurrency 64 --group 'ChatGPT-API log'` scores a single-tenant CSV with known attribution. A group-labelled CSV uses its per-row labels. The current SLO file lacks BurstGPT targets, so the tool prints `SLOs not yet defined`. The SLO file is read-only.
- Files: `eval/goodput.py`, `tests/test_goodput.py`. Four synthetic cases repeated 20 times: `80 passed in 0.78s`. Full Windows suite: `141 passed, 1 skipped in 12.77s`. No measured goodput or DGX result is claimed.
