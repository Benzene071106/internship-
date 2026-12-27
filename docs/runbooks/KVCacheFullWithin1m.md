# KVCacheFullWithin1m

**Meaning:** the vLLM KV cache is filling so fast that it will be full within a minute. When it is full, new requests wait, and the time to the first token (TTFT) jumps from under a second to many seconds.

**How far to trust it:** tested in simulation only, and most of its alarms were false on new traffic ([results](../f4_v3.md)). It says nothing about slowness with a half-empty cache, such as many long prompts at once.

1. Look at `vllm:kv_cache_usage_perc` and `gateway_inflight_by_probe` by group. Which tenant grew in the last minute?
2. Lower that tenant's in-flight limit in `group_limits`, or start the policy `configs/policies/burst_cap.yaml`. There is about half a minute, so decide on the limit beforehand.
3. If all tenants grew together, this is a normal peak and the server is too small. Any change to the server goes through the F2 gate (`python scripts/f2_gate.py`).
4. It stops when the cache is on course for less than 70%.
