# Several clusters

Two or more Kubernetes clusters can serve the same teams. Each has its own Gateways and vLLM, and all count team limits together in one PostgreSQL. If a whole cluster dies, the others go on.

[`deploy/k8s/cluster`](../deploy/k8s/cluster/kustomization.yaml) is one such cluster. It is the [normal deployment](kubernetes.md) without the database, the Console and the monitoring. To set it up:

1. Run PostgreSQL where every cluster reaches it, not inside one of them. Give each cluster its address in the secret `database`. The connection leaves the cluster, so end the address with `?sslmode=verify-full`.
2. Set `shared_limits.gateways` in every cluster to the number of Gateways in **all** clusters together.
3. Give every cluster the same tenant keys.
4. Put a load balancer in front that checks `/health` of each cluster. The repository does not contain one.
5. In [`network.yaml`](../deploy/k8s/cluster/network.yaml), replace `0.0.0.0/0` with the addresses of the load balancer and the database.

## What to know

- **The database is the part they all share.** While it is away, each Gateway enforces its share of the limits, as [within one cluster](high_availability.md).
- **Distance costs time.** Each request of a team with a limit makes one call to the database before it starts.
- **Each cluster keeps its own request log.** Reports need all of them.
- Incidents and Console sign-ins belong to one cluster. Only the limits are shared.

The test is [`clusters.py`](../deploy/k8s/clusters.py): two clusters on one of GitHub's machines, with a fake model. Its pass marks were [fixed before the first run](evidence/phase3_cluster_prereg.md). It passed four runs of four: a switched-off cluster lost only the 10 requests that ran in it, and its 4 places were free for the other cluster within 14 s.
