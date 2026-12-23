# Known limits

- F1 is CANDIDATE. The early 25.9% median TTFT APE may include prefix-cache reuse. Clean confirmation is pending. [Sweep audit](prefix_cache_audit.md)
- Prefix-cache reuse biased the gateway A/A control. Dry run 4 showed 137.7 ms TTFT p95 in direct_1 and about 52 ms in later arms. With #39's per-arm salt, dry run 5 put all four A/A arms at 118–154 ms. Roughly 150 ms is the observed uncached TTFT p95 at 10 req/s for 256:64. [Run evidence and paths](crosscheck_diagnosis.md#december-12-dry-run-evidence)
- The port 8001 TIME_WAIT fix landed in #23. The gateway job completed all 5 steps in dry run 4. [Run evidence and paths](crosscheck_diagnosis.md#december-12-dry-run-evidence)
- The measured gateway dry-run arms were 30 seconds. Their verdicts are diagnostic and cannot establish acceptance. [Run evidence and paths](crosscheck_diagnosis.md#december-12-dry-run-evidence)
- Cross-check workload matching has only been verified by CPU tests.
- The F4 demo backtest uses SYNTHETIC series. The MODELED onset evaluation uses BurstGPT arrivals with formula-generated latency. [Demo backtest](f4_trend.md) · [Onset evaluation](f4_v2_results.md)
- The replay operator stream plays back captured traffic. It is not a live GPU feed.
- The operator app reads frames from its configured browser data source. [Operator app](app.md)
- The ITL targets are provisional.
- Daily token budgets reserve each running request's output cap for every completion it asks for (1 token for a chat without a cap, unless [`default_max_tokens`](tenant_quotas.md#what-counts) is set) and an estimate of its prompt at four characters per token. Other scripts such as Hindi are undercounted until the upstream reports the real number, and the last request that is let in can still exceed the budget. [Stress review](reviews/stress-2026-12-17.md)
- With `auth: off`, as in the demo config, tenant identity is the unauthenticated `X-Group` header, so a client can claim another tenant. The recorded fairness runs used this mode and assume trusted callers. With `auth: required` the tenant comes from the credential. [Hardening roadmap](roadmap_hardening.md)
