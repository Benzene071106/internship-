# KVCacheWillSaturateIn10m

**Meaning:** vLLM KV-cache use is above 60% and its 5-minute trend reaches 95% within 10 minutes. Past that point vLLM preempts requests and TTFT rises sharply.

1. Confirm load: `vllm:num_requests_running`, `vllm:num_requests_waiting`, and per-group in-flight on the gateway dashboard.
2. Identify the tenant driving it from gateway per-group request shapes (long prompts or long outputs).
3. Apply the existing policy: lower that group's `group_limits` in-flight cap, or activate `configs/policies/burst_cap.yaml`.
4. Any serving-capacity change goes through `changes/` and the F2 gate (`python scripts/f2_gate.py`).
5. Resolve when the trend no longer projects above 95%.
