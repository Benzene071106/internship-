# Tenant quotas

Set `policy_path` in gateway.yaml relative to that file. The policy can include a top-level `daily_token_budget` mapping from a tenant to a nonnegative integer token count. The tenant comes from the credential, or from `X-Group` with `auth: off`. The quota uses reported prompt plus output tokens, attributed to the request's UTC start date. It restores current-day usage from the same log on restart. Keep that log available and use one gateway process for enforcement.

An exhausted budget rejects new admissions with HTTP 429 and `Retry-After` in seconds until UTC midnight. In-flight requests can finish above the budget because upstream usage is reported after admission.

## What counts

Limits count what a request makes the GPU do, not how the request is written ([`gateway/demand.py`](../gateway/demand.py)):

- **In-flight limits count generations.** `n: 4`, `best_of: 4` or a list of four prompts takes four slots. A request that needs more slots than the tenant's limit gets 400, because waiting would not help.
- **The reservation is the whole possible output and an estimate of the prompt** (four characters per token). The output part is the output cap times the number of generations. The cap is read as vLLM 0.11.1 reads it: `max_tokens` on `/v1/completions` (16 if absent; the Gateway removes `max_completion_tokens` there, because vLLM would let it overrule `max_tokens`), and `max_completion_tokens`, then `max_tokens`, on a chat. Counts must be whole numbers. `"64"` and `64.0` get 400.
- **A chat without a cap may fill the model's context**, and only 1 token is reserved for it. Set `default_max_tokens: 2048` (your number) in gateway.yaml to write a cap into such requests. It applies to tenants with a daily budget or a tokens-per-minute limit, and to everyone when [fair queueing](fair_queue.md) is on.
- **Long answers can be capped for each tenant.** `max_output_tokens: {batch: 4096}` in the policy file refuses a larger `max_tokens` with 400, and is written into requests that set no cap. It works without any other limit.
- **Hanging up does not make tokens free.** For the same tenants the Gateway asks vLLM to report usage with every piece (`continuous_usage_stats`), so an interrupted request is charged for what was generated so far. Those clients see a `usage` field in every piece. A request dropped before its first piece is not charged tokens, only one request.

## Per-minute limits

The same policy file can limit how fast a tenant may go:

```yaml
daily_token_budget: {batch: 2000000}
tokens_per_minute: {batch: 60000}
requests_per_minute: {batch: 120}
```

A name the Gateway does not know, in this file or in gateway.yaml, stops it from starting, with a hint at the right one. Otherwise `tokens_per_minutes` would mean no limit at all, and nothing would say so. The names of tenants are not checked: a limit for a tenant that does not exist limits nobody.

Each limit is a bucket that holds one minute's allowance and refills steadily, so a tenant can use a minute's worth at once and then gets the average rate. At admission a request is charged its [whole possible output](#what-counts). When it ends, that is replaced by the prompt and output tokens it really used. A request that turns out larger than the allowance puts the tenant in debt, and its next requests get HTTP 429 with `Retry-After` until the debt has refilled.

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
