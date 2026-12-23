# GatewayStalled and VLLMStalled

**Meaning:** `GatewayStalled` is about one tenant, seen from the Gateway. `VLLMStalled` is about one vLLM replica, seen from its own metrics, and it holds the first one back. Requests are in flight but vLLM has sent no output for them for 2 minutes. A long generation that still streams does not count. Typical cause: a hung backend. With the 600 s gateway timeout, no 504 appears for up to 10 minutes, so this alert fires first.

1. Is vLLM responsive? `curl -s -m 5 127.0.0.1:8000/health` and a 1-token completion with a short timeout.
2. GPU state: `nvidia-smi` — 0% utilisation with requests in flight points to a hang; 100% with a long queue points to overload (see `RequestQueueBuilding`).
3. If hung, restart vLLM (only a process you own, by PID). In-flight requests will fail; that is expected.
4. If overloaded, [limit the heaviest tenant](LimitATenant.md).
5. Resolves when output resumes or nothing is in flight.
