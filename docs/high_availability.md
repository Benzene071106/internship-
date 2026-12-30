# When a server dies

Two Gateways run side by side and count team limits together in PostgreSQL. Either may die. The database may die too.

**Proof so far.** Real processes, a real database, real kills. The model server is a mock and everything ran on one machine, so this says nothing about GPUs, real vLLM or a real network. That holds for the Kubernetes test too: no separate servers.

## What clients notice

The same faults in front of a real vLLM are planned in [ha_gpu.md](ha_gpu.md), not run yet.

From one run of `python -m stress.ha_drill` ([numbers](evidence/ha_drill.json)): 20 steady clients, and 14 more that push one team against its limit of 8 requests at a time.

| What happens | Clients notice | Measured |
|---|---|---|
| Both Gateways are updated, one after the other | Nothing | 392 of 392 admitted answers complete |
| A Gateway is killed | Answers running there are cut off. New requests go to the other. | 14 cut off. Its places under the limit are free again after 14 s. |
| One of two model servers stops | Answers running there may fail | None failed in this run |
| The database is killed | Nothing | 115 of 115 admitted answers complete |
| The database's disk is lost | Nothing | Rebuilt from the backup in 0.3 s (it is tiny), with all 12,181 counted tokens |

"Clients" here means a client behind a load balancer that checks `/health` every second, and that tries again only when it got no connection.

The same on Kubernetes, in [GitHub's checks](https://github.com/Benzene071106/internship-/actions/runs/51793688893) on 25 December 2026. The four "nodes" are containers on one machine:

| What happens | Clients got |
|---|---|
| An update of both Gateways | 27,369 of 27,369 answers |
| An update that cannot start | 17,015 of 17,015 answers. It undid itself. |
| The database pod is killed | No failure |
| The database is restored from the backup | Back in 6 s, with everything written 3 s before |
| A node with a Gateway is switched off | 40,528 answers, 22 cut off, none refused for good. The longest wait was 9 s. In [a later run](https://github.com/Benzene071106/internship-/actions/runs/52093443742) one client of 39,232 requests gave up: until Kubernetes notices the dead node, new connections still go there, and all of its 10 tries in 20 s did. |
| A Console is killed | The browser stays signed in on the other one |
| The active notifier is killed | The other one took over in 2 s and knew the open incident |
| One Prometheus and one Alertmanager are stopped | An alert still arrives. With both pairs complete, one message goes out, not four. |

## How it works

```yaml
shared_limits: {gateways: 2}   # as many as really run
drain_s: 620                   # longer than timeout_s
```

The address comes from `OPS_DATABASE_URL` or `OPS_DATABASE_URL_FILE`. Install the package with `pip install -e ".[ha]"`. Without `shared_limits` nothing changes: one Gateway, no database.

- **Admission** is one database call per request ([shared.sql](../gateway/shared.sql)). It locks the team's row, so two Gateways cannot give away the same place. Teams without limits never touch the database.
- **A dead Gateway** is forgotten after 15 seconds without a sign of life, and so are its running requests.
- **Without the database** each Gateway enforces an equal share of every limit: the requests at a time, the per-minute allowance and what is left of today's tokens. A request waits at most half a second to find out, later ones not at all. What was used meanwhile is counted once the database is back.
- **Stopping.** With `drain_s`, a Gateway that gets SIGTERM fails its health check, finishes what runs, and closes each connection after one more answer.

## Where it is not exact

- When the database is lost or comes back, a team can run more than its limit for as long as the answers that were already running last. With two Gateways the worst case is one and a half times the limit.
- If only one Gateway loses the database, the other still grants the full limit. The worst case is the same.
- A share is at least 1, so a limit of 1 becomes 2 while the database is away.
- Gateway sessions use `synchronous_commit=off`. Admission can return before the primary flushes WAL. Background completion batches wait only for local durability before the Gateway drops the batch. Neither path delays the client for standby replication. A crash can lose recent unflushed admissions, and asynchronous failover can lose updates the standby has yet to receive and replay.
- The [fair queue](fair_queue.md) works per Gateway, each with its part of `max_pending_tokens`. `late_warning` cannot be combined with `shared_limits`.

## PostgreSQL hot standby

The base provides a separate PostgreSQL StatefulSet and volume for one physical standby. Kubernetes places it on a different node from the primary. It uses the existing PostgreSQL image and replication credentials. Deploy this Gateway revision, confirm both Gateways share the store, then commission the standby from the repository root:

```bash
sh deploy/k8s/pg-standby.sh enable --context CLUSTER
```

Commissioning starts the standby with `pg_basebackup` and verifies that `ops_standby` streams asynchronously. PostgreSQL must have an empty `synchronous_standby_names`. If upgrading from the synchronous review revision, run `ALTER SYSTEM RESET synchronous_standby_names` and then `SELECT pg_reload_conf()` on the primary. Verify the setting is empty before commissioning.

When the standby is unavailable, the primary continues to accept writes and the Gateways continue to share limits. On promotion, the standby replays the WAL it has received. Acknowledged writes beyond that point can be lost. The loss window depends on replication lag at failure and can include the entire interval since the standby last caught up. This setup has no fixed recovery point bound. Monitor `pg_stat_replication` and the standby's receive and replay LSNs. A planned switch can quiesce writes and wait for a recorded primary flush position before fencing. The failure drill verifies a pre-crash replay watermark and separately verifies admissions and writes while the standby is down.

### Promote after losing the primary

1. Confirm the original primary is down. Ensure its node and storage are fenced if the node is unreachable or Kubernetes cannot confirm that the process stopped. Fencing must prevent the old PostgreSQL process from serving or writing, even if the node returns. Removing a Kubernetes pod object alone does not fence a dead or partitioned node.
2. Run `sh deploy/k8s/pg-standby.sh promote --context CLUSTER`. The command takes the old primary out of the Service, scales it to zero and waits for the old pod to disappear. If an unreachable node has already been fenced outside Kubernetes, use `promote --primary-fenced --context CLUSTER` to remove its stale pod object. If promotion is interrupted, rerun the command after verifying the fence.
3. The command calls `pg_promote`, checks the standby has exited recovery, and switches the existing `postgres` Service to the promoted pod. Gateway connection pools reconnect using the same address. Verify both report `gateway_shared_limits_up 1` and the backup reconnects.
4. Keep the former primary scaled to zero. Update your deployment source to preserve the promoted Service selector and StatefulSet replica counts before applying it again. Following promotion, the database runs with one writable copy. Restore redundancy in a reviewed maintenance window by taking a new physical copy from the promoted timeline. Keep the old volume for recovery and use a fresh volume for a rebuild.

Use the backup procedure for disaster recovery if both copies are lost. Before restoring, fence both old instances and reconcile the single-primary Service and StatefulSet configuration. A standby volume from a different timeline must be rebuilt before enabling replication again. The restore script requires the original Service selector and the standby scaled to zero.

See the [preregistered smoke criteria](evidence/pg_standby_prereg.md) for the Kubernetes failure drill.

## Backup

[`backup.sh`](../deploy/k8s/base/postgres/backup.sh) runs all the time, on another node than the database. It takes a full copy at the start, daily, and after every interruption, and streams each change as it happens. Copies stay for 7 days. In Kubernetes the pod is not ready while no complete copy exists or no change arrived for 5 minutes.

Not covered: the loss of both nodes, and mistakes older than 7 days. Put the backup volume on storage outside the cluster for that.

### Restore the database

```bash
deploy/k8s/restore.sh        # takes kubectl options, such as --context NAME
```

It stops the database, moves the old data aside on the same volume, rebuilds it from the newest copy and starts it. If the volume is gone, first run `kubectl -n ops-preflight delete pvc data-postgres-0`. The plan's targets are 15 minutes to recover and 5 minutes of lost data.

## Two notifiers

Set `shared_state: true` in the notifier's configuration and `OPS_DATABASE_URL` in its environment, then start two. One is active and sends messages. The other answers 503 and takes over, with every open incident, when the first one dies. Alertmanager repeats an alert that got a 503. The [Kubernetes files](kubernetes.md) run two.

[Tested](../tests/test_shared_incidents.py) with real processes: it took over within 10 seconds of a kill, paged nobody twice, and kept going from memory while the database was away. After a power cut it takes about 15 seconds longer to notice; that is not tested. Each notifier writes the postmortems of its own turns to its own disk. If both lose the database for good, or a network fault separates them, two may send. A page sent twice is better than none.

## Two Consoles

Give each Console `OPS_DATABASE_URL`. Sign-ins, single sign-on and the history of verdicts and approvals are then in PostgreSQL, so a browser stays signed in when one Console dies, and a sign-out counts on both. Without the database nobody is signed in, because an ended session must not go on working: the pages answer 503, and **API keys still work**. The database holds only a hash of each session cookie.

On the command line, `python -m twinloop --database ...` uses the same history.

## Two Prometheus servers and two Alertmanagers

Both Prometheus servers read every pod and send every alert to both Alertmanagers. Those tell each other what they have sent, so one message goes out. Each Prometheus also watches the other three. After an outage a Prometheus has a gap in its own data; the other one does not.

One Gateway of two that is down is a ticket (`ScrapeTargetDown`). `GatewayDown` pages when none is left.

If the whole cluster dies, nothing in it can tell you. Point the `heartbeat` receiver in [`alertmanager.config.yaml`](../deploy/k8s/base/alertmanager.config.yaml) at a service outside, and open the network to it. [How](paging.md#3-an-alarm-for-when-the-monitoring-dies).

## Updates that undo themselves

```bash
python deploy/k8s/update.py YOUR_OVERLAY     # --timeout SECONDS, --context NAME
```

It applies the overlay and waits. If a program does not become ready, it puts back the image, command and configuration of every program, and exits with 1. Services, network policies, secrets and data are not put back. It only notices what the readiness checks notice: an update that starts and then gives wrong answers stays.

## What still exists once

| Part | If it dies |
|---|---|
| PostgreSQL writer | While the Service switches, Gateways use local shares and Console sign-ins wait. An operator promotes the standby after fencing. |
| The cluster itself | Everything stops. Several clusters are not built. |
