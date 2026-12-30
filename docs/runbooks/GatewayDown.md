# GatewayDown

**Meaning:** In the last 2 minutes Prometheus could not reach the Gateway's `/metrics` most of the time, or it no longer has a Gateway to ask (a deleted pod). One restart of up to 45 seconds does not page; a crash loop does. With several Gateways it pages when none of them answers. Every tenant is affected: this is a SEV1. The other Gateway alerts stay silent, because their data comes from the Gateway.

1. Does it answer from its own host? `curl -s -m 5 127.0.0.1:8001/health`. If it does, the network or the scrape is broken, not the Gateway.
2. Is the process there? On Kubernetes: `kubectl -n ops-preflight get pods -l app=gateway` and `kubectl logs --previous`. With Compose: `docker compose ps gateway` and `docker compose logs gateway`.
3. Look at the last lines of its log. A refusal to start names the cause: a bad configuration file, a missing key file, or no space for the request log.
4. If it broke after a change, undo the change first.
5. Restart it. Token budgets are restored from the request log. Requests that were running are lost.
6. Resolves at the next successful scrape.
