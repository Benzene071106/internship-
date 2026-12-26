# GatewayLimitsNotShared

**Meaning:** a Gateway cannot reach PostgreSQL. It still serves every request, but enforces only its share of each limit: half, with two Gateways. Users see nothing, except a team that uses more than half of its limit through one Gateway: it gets 429 answers early.

1. One Gateway or all? The `instance` label. One: look at its network. All: look at the database.
2. Is the database running? `kubectl -n ops-preflight get pods -l app=postgres`, then `kubectl -n ops-preflight logs postgres-0`.
3. Is it waiting for a dead node? `kubectl get nodes`. The volume belongs to one node, so the pod waits for that node to return.
4. If the node or its volume will not come back, [restore the backup](../high_availability.md#restore-the-database).
5. Resolves by itself a few seconds after the database answers. What was used meanwhile is then counted.
