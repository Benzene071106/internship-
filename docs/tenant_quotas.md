# Tenant quotas

Set `policy_path` in gateway.yaml relative to that file. The policy can include a top-level `daily_token_budget` mapping from a tenant to a nonnegative integer token count. The tenant comes from the credential, or from `X-Group` with `auth: off`. The quota uses reported prompt plus output tokens, attributed to the request's UTC start date. It restores current-day usage from the same log on restart. Keep that log available and use one gateway process for enforcement.

An exhausted budget rejects new admissions with HTTP 429 and `Retry-After` in seconds until UTC midnight. In-flight requests can finish above the budget because upstream usage is reported after admission.

## Per-minute limits

The same policy file can limit how fast a tenant may go:

```yaml
daily_token_budget: {batch: 2000000}
tokens_per_minute: {batch: 60000}
requests_per_minute: {batch: 120}
```

Each limit is a bucket that holds one minute's allowance and refills steadily, so a tenant can use a minute's worth at once and then gets the average rate. At admission a request is charged its `max_tokens` (1 if it sets none). When it ends, that is replaced by the prompt and output tokens it really used. A request that turns out larger than the allowance puts the tenant in debt, and its next requests get HTTP 429 with `Retry-After` until the debt has refilled.

Limits:

- Prompt tokens are known only when a request ends, so several large prompts sent together can overshoot. The debt is paid back afterwards.
- `Retry-After` counts running requests at their full `max_tokens`, so it can be longer than needed.
- The buckets are in memory and start full after a restart. Several Gateways would each allow the full rate.

## Cost by tenant

```bash
python -m gateway.cost GATEWAY.jsonl --rate <price of one GPU-hour> --currency INR --out out/cost
```

Give it several files if the log is [split by day](data.md#the-request-log). This writes a weekly table (`--period day` for daily) with GPU seconds and cost per tenant. At every moment the GPU's time is split equally between the requests in flight on it, separately for each replica. The shares add up to the time during which at least one request was in flight. Idle time is charged to no one, so the total is less than the price of owning the GPU. The rate is an input. This project does not claim one.

An equal split is simple and easy to explain, but it charges a short prompt as much per second as a long one. Queueing inside vLLM counts as time in flight.

## Daily usage

Run `python scripts/usage_report.py GATEWAY.jsonl --out out/usage` for the daily Markdown and CSV. Use `python scripts/fairness.py` for the mock backend, CPU comparison with the existing policy.
