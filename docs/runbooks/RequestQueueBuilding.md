# RequestQueueBuilding

In Grafana Cloud this alert is called `VLLMQueueBuilding`.

**Meaning:** more than 8 requests are waiting in vLLM and the queue has grown for 5 minutes. TTFT SLO burn usually follows.

1. Check whether `KVCacheWillSaturateIn10m` is also firing (memory-bound) or GPU utilisation is at 100% (compute-bound).
2. Find the group adding load on the gateway dashboard.
3. [Limit that tenant](LimitATenant.md), rather than letting all of them queue.
4. Capacity changes go through `changes/` and the F2 gate.
5. Resolve when the queue is draining (derivative negative) or below 8.
