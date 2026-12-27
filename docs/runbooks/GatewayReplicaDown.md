# GatewayReplicaDown

**Meaning:** the Gateway cannot connect to one vLLM replica, or the replica fails `/health`. Requests go to the other replicas, so users see less capacity, not errors. If every replica is down, `GatewayServerErrors` pages as well.

1. Which replica? The `replica` label is the host and port from `upstream_urls`.
2. Is vLLM running there? `curl -s -m 5 http://<replica>/health`. On Kubernetes: `kubectl -n ops-preflight get pods -l app=vllm`, then `kubectl logs --previous` for a crash.
3. Can the remaining replicas carry the load? Check `gateway_replica_inflight`, the vLLM queue and KV cache use. If not, [limit the heaviest tenant](LimitATenant.md) before users notice.
4. Restart only a replica that you own. The Gateway tries it again within 10 seconds.
5. Resolves about 5 minutes after the last failed attempt.
