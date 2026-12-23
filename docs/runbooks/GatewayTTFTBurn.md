# GatewayTTFTBurn, GatewayTTFTSlow and GatewayITLSlow

**Meaning:** users wait too long. In Grafana Cloud, `VLLMTTFTp95High` is the coarse version: 95% of first tokens take up to 5 s or more, over all tenants together.

**GatewayTTFTSlow** pages when more than half of a tenant's requests miss the first-token target over 10 minutes and over the last minute, and at least 10 were slow. It means users wait now. **GatewayTTFTBurn** measures the error budget: it catches smaller problems that last. While the first is open, Alertmanager holds back the page of the second for the same tenant. **GatewayITLSlow** is the same check for the time between tokens. It is a ticket, because [those targets are provisional](../itl_slo_rationale.md). Causes to rule out first: GPU clocks lowered by heat or power (`nvidia-smi -q -d PERFORMANCE`), and too many requests at once.

1. One tenant or all? Compare first-token times by `group` on the Fleet dashboard. One: look at its prompt sizes and request rate. All: go on with 2.
2. Are requests waiting? `vllm:num_requests_waiting` above 0 for minutes means too much load. Find the tenant with the most `gateway_inflight` and [limit it](LimitATenant.md).
3. Is memory the limit? `vllm:kv_cache_usage_perc` near 1 means that vLLM stops and restarts requests. Long prompts or outputs do this. Limit that tenant too.
4. No queue, but slow? Check the GPU clocks and the host's CPU: [GPUClockThrottled](GPUClockThrottled.md), [HostCPUSaturated](HostCPUSaturated.md).
5. Did something change shortly before? The incident timeline lists restarts and new configurations. Undo the change first and ask later.
6. It resolves when the short window is back within the target. Note the cause and the effect on each tenant.
