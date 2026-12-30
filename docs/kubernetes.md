# From one GPU to one cluster

The measured work in this repository uses one GPU, one model and one vLLM process. This page covers what already works with several replicas, how to deploy it, and what still assumes one of something.

## Several vLLM replicas

Replace `upstream_url` in the gateway configuration with a list. Give each vLLM process its own URL, not a load balancer in front of them:

```yaml
upstream_urls: ["http://vllm-0.vllm:8000", "http://vllm-1.vllm:8000"]
```

- **Routing.** Each request goes to the replica with the fewest requests in flight from this Gateway, then to the least recently used one. The Gateway does not look at KV-cache use, prompt length or prefix-cache contents.
- **Failure.** If a replica refuses a connection, or does not accept one within 5 seconds, the request moves to another replica and the failed one is skipped for 10 seconds. A request that may have reached a replica is never repeated, because that could run the same generation twice. The client gets an error instead.
- **Health.** `GET /health` returns 200 while at least one replica passes its own `/health`. It also marks failing replicas, so poll it.
- **Telemetry.** `gateway_replica_requests_total{replica,outcome}`, `gateway_replica_inflight` and `gateway_replica_up`. With more than one replica, each request-log row has a `replica` field. The `GatewayReplicaDown` alert opens a ticket.

## Kubernetes

`deploy/k8s/base` holds two Gateways on two nodes, [the database they share, and its backup](high_availability.md), two incident notifiers, two Prometheus servers, two Alertmanagers, two Consoles and a network policy. `deploy/k8s/kind` adds two mock vLLM replicas for a laptop or CI. With Docker, kind and kubectl installed:

```bash
python deploy/k8s/smoke.py --keep    # creates the cluster, tests it and leaves it running
```

For a real cluster:

1. Build the two images named in [`deploy/k8s/Dockerfile`](../deploy/k8s/Dockerfile) and the one in [`Dockerfile.postgres`](../deploy/k8s/Dockerfile.postgres), push the last two to your registry, and set `images:` in your own overlay.
2. Create the secrets. The base fails to start without them:

   ```bash
   kubectl -n ops-preflight create secret generic gateway-keys --from-file=tenants.yaml
   kubectl -n ops-preflight create secret generic console-keys --from-file=keys
   # The notifier's API keys: python -m incidents.auth new alertmanager --scope alerts --file keys
   kubectl -n ops-preflight create secret generic notifier-keys --from-file=keys
   # The key that the command above printed, in a file named alertmanager
   kubectl -n ops-preflight create secret generic alertmanager-key --from-file=alertmanager
   # Five files with a password each, and three addresses, such as postgresql://gateway:PASSWORD@postgres/gateway
   kubectl -n ops-preflight create secret generic database --from-file=postgres --from-file=gateway --from-file=notifier \
     --from-file=console --from-file=backup --from-file=gateway-url --from-file=notifier-url --from-file=console-url
   ```

3. Run vLLM as a StatefulSet with a headless Service named `vllm` and the pod label `app: vllm`, or change `upstream_urls` and the network policy to match yours. This repository has no vLLM GPU manifest, because none has been tested.
4. Put an HTTPS ingress in front. The Console's session cookie needs HTTPS. Label its namespace, or nothing can reach the services: `kubectl label namespace <name> ops-preflight/clients=true`.
5. Give the notifiers a channel. The base only writes messages to a file, so **nobody is paged** until you do. In your overlay, replace `notifier.yaml` in the ConfigMap `notifier-config`, pass the channel's secret as an environment variable, and add a network policy that lets `app: notifier` reach that service.
6. Match [`prometheus.config.yaml`](../deploy/k8s/base/prometheus.config.yaml) to your vLLM pods. For alert rules of your own, add a file `NAME.rules.yml` to the ConfigMap `prometheus-config` in your overlay. The alerts on GPUs and hosts need exporters that are not part of these files.
7. Commission the asynchronous PostgreSQL standby and review the failover runbook. [PostgreSQL hot standby](high_availability.md#postgresql-hot-standby)
8. Later, update with [`update.py`](high_availability.md#updates-that-undo-themselves). Signing in with OIDC or sending traces needs a network policy of your own for that address.

The pods run as UID 10001 with read-only root filesystems, no capabilities and no service-account token, in a namespace that enforces the `restricted` pod security level. All network traffic is closed unless a policy in [`network.yaml`](../deploy/k8s/base/network.yaml) opens it: only the Gateway and Prometheus reach vLLM, and the Gateway cannot call out to anything but vLLM. This has no effect on a cluster whose network plugin ignores NetworkPolicy.

### What the CI test checks

[`k8s.yml`](../.github/workflows/k8s.yml) runs `smoke.py` on a fresh kind cluster: authentication, an even split over two replicas, the allowed and blocked network paths, read-only roots, no failed requests after a replica is removed, traffic returning when it comes back, and the request log surviving a Gateway pod replacement. Then, with clients sending all the time: one limit over two Gateways, an update of both, the loss of the database, a restore from the backup, standby loss under load, fenced promotion of the asynchronous standby, and a node that is switched off. One of the two notifiers is killed as well, and the other must know the open incident. A browser session must outlive its Console. A request raises an alert that must arrive as one message through both monitoring pairs, and again with one of each left. An update that cannot start must undo itself. The replicas are mocks, so it says nothing about GPU scheduling, real vLLM behaviour or performance.

## What still assumes one

| Part | Limit today | Needed to go further |
|---|---|---|
| PostgreSQL | A primary and an asynchronous standby on separate nodes when commissioned. Gateways enforce local shares during the switch. | Operator fencing and promotion |
| Routing | Counts requests, not tokens or KV-cache use | A load signal from vLLM's own metrics |
| Models | One model per Gateway. Requests are not routed by `model`. | A replica set per model |
| Twin (F1, F2) | Fitted on one model, one vLLM configuration and one B200. A second replica doubles nothing in its predictions. | A sweep per deployment, and predictions per replica |
| Autoscaling | None | A scaler on waiting requests, checked by F2 before use |
| Clusters | One | A central place that reads the Prometheus servers of each cluster |
