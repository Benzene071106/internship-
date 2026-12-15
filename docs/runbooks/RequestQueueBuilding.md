# RequestQueueBuilding

**Meaning:** more than 8 requests are waiting in vLLM and the queue has grown for 5 minutes. TTFT SLO burn usually follows.

1. Check whether `KVCacheWillSaturateIn10m` is also firing (memory-bound) or GPU utilisation is at 100% (compute-bound).
2. Find the group adding load on the gateway dashboard.
3. Shed or cap the lowest-priority group per `configs/policies/burst_cap.yaml`; return 429 rather than letting all groups queue.
4. Capacity changes go through `changes/` and the F2 gate.
5. Resolve when the queue is draining (derivative negative) or below 8.
