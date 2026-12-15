# Tenant quotas

Set `policy_path` in gateway.yaml relative to that file. The policy can include a top-level `daily_token_budget` mapping from the trusted `X-Group` tenant to a nonnegative integer token count. The quota uses reported prompt plus output tokens, attributed to the request's UTC start date. It restores current-day usage from the same log on restart. Keep that log available and use one gateway process for enforcement.

An exhausted budget rejects new admissions with HTTP 429 and `Retry-After` in seconds until UTC midnight. In-flight requests can finish above the budget because upstream usage is reported after admission.

Run `python scripts/usage_report.py GATEWAY.jsonl --out out/usage` for the daily Markdown and CSV. Use `python scripts/fairness.py` for the mock backend, CPU comparison with the existing policy.
