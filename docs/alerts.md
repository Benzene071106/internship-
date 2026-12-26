# Alerts

Every production alert, in one place. A **page** wakes a person. A **ticket** waits for the next working day. The rules are in [`availability.yml`](../monitoring/rules/availability.yml), [`predictive.yml`](../monitoring/rules/predictive.yml) and the output of [`render_rules.py`](../monitoring/render_rules.py), which reads the targets from [`slos.yaml`](../configs/slos.yaml). How well they work is measured in the [fault scorecard](scorecard.md).

## Users are affected

| Alert | Tier | Fires when | |
|---|---|---|---|
| `GatewayDown` | page | The Gateway did not answer most scrapes of the last 2 minutes, or its target is gone. With several Gateways: none of them | [Runbook](runbooks/GatewayDown.md) |
| `GatewayServerErrors` | page | More than 5% of a tenant's requests fail with a 5xx | [Runbook](runbooks/GatewayServerErrors.md) |
| `GatewayErrorsOverBudget` | ticket | A tenant's failures use up the 99.5% availability target too fast, over 6 hours or 3 days | [Runbook](runbooks/GatewayErrorsOverBudget.md) |
| `GatewayStalled` | page | A tenant's requests are running and vLLM has sent nothing for 2 minutes | [Runbook](runbooks/GatewayStalled.md) |
| `VLLMStalled` | page | One replica has requests running and has made no token for 2 minutes | [Runbook](runbooks/GatewayStalled.md) |
| `SyntheticProbeFailing` | page | A one-token test request has failed for 3 minutes and nothing else explains it | [Runbook](runbooks/SyntheticProbeFailing.md) |
| `GatewayTTFTSlow` | page | More than half of a tenant's requests miss the first-token target now | [Runbook](runbooks/GatewayTTFTBurn.md) |
| `GatewayTTFTBurn` | page, ticket or info | The first-token error budget burns 14.4, 6 or 1 times too fast | [Runbook](runbooks/GatewayTTFTBurn.md) |
| `GatewayITLSlow` | ticket | More than half of a tenant's requests miss the inter-token target now | [Runbook](runbooks/GatewayTTFTBurn.md) |

## Users will be affected soon

| Alert | Tier | Fires when | |
|---|---|---|---|
| `KVCacheWillSaturateIn10m` | page | The KV cache is over 60% and on course for 95% within 10 minutes | [Runbook](runbooks/KVCacheWillSaturateIn10m.md) |
| `RequestQueueBuilding` | ticket | More than 8 requests wait in vLLM and the queue has grown for 5 minutes | [Runbook](runbooks/RequestQueueBuilding.md) |
| `HostMemoryWillExhaustIn1h` | ticket | Under 20% free and on course for zero within an hour | [Runbook](runbooks/HostMemoryWillExhaustIn1h.md) |
| `HostDiskWillFillIn4h` | ticket | Under 25% free and on course for full within 4 hours | [Runbook](runbooks/HostDiskWillFillIn4h.md) |
| `GatewayReplicaDown` | ticket | One replica refuses connections; the Gateway routes around it | [Runbook](runbooks/GatewayReplicaDown.md) |
| `GatewayLimitsNotShared` | ticket | A Gateway cannot reach the shared database; it enforces its share of each limit | [Runbook](runbooks/GatewayLimitsNotShared.md) |

## The GPU

| Alert | Tier | Fires when | |
|---|---|---|---|
| `GPUHardwareError` | page | XID 48, 64, 79 or 95, or a new uncorrectable memory error | [Runbook](runbooks/GPUHardwareError.md) |
| `GPUUnreadable` | page | NVML cannot read the GPU | [Runbook](runbooks/GPUHardwareError.md) |
| `GPUDriverError` | ticket | Any other XID except 45, which is ordinary process cleanup | [Runbook](runbooks/GPUHardwareError.md) |

## Monitoring itself

| Alert | Tier | Fires when | |
|---|---|---|---|
| `Watchdog` | info | Always. An outside service raises the alarm when it stops. | [Runbook](runbooks/Watchdog.md) |
| `NotifierRejectingAlerts` | page | The notifier refused a request, so an alert may have reached nobody | [Runbook](runbooks/NotifierRejectingAlerts.md) |
| `NotifierPageUndelivered` | page | A phone channel has not taken a message for 3 minutes | [Runbook](runbooks/NotifierUndelivered.md) |
| `NotifierMessageUndelivered` | ticket | Chat, mail or Jira has not taken a message for 10 minutes | [Runbook](runbooks/NotifierUndelivered.md) |
| `IncidentStoreFailing` | ticket | The notifier cannot write incidents or postmortems to disk | [Runbook](runbooks/IncidentStoreFailing.md) |
| `ScrapeTargetDown` | ticket | A source of metrics has been silent for 5 minutes | [Runbook](runbooks/ScrapeTargetDown.md) |
| `TelemetrySignalMissing` | ticket | A source answers, but a metric that alerts need is gone, for example after an upgrade | [Runbook](runbooks/TelemetryWrong.md) |
| `TelemetryFrozen` | ticket | A source answers with old numbers | [Runbook](runbooks/TelemetryWrong.md) |
| `TelemetryContradicts` | ticket | The Gateway receives answers that no vLLM claims to make | [Runbook](runbooks/TelemetryWrong.md) |
| `TelemetryImpossible` | ticket | A value that cannot be, such as a cache that is 4700% full | [Runbook](runbooks/TelemetryWrong.md) |
| `TelemetryGaps` | ticket | A source dropped out three times in 15 minutes | [Runbook](runbooks/TelemetryWrong.md) |
| `ClockWrong` | ticket | A host's clock is more than 5 s away from the clock of Prometheus | [Runbook](runbooks/TelemetryWrong.md) |
| `MonitoringFailing` | ticket | Prometheus or Alertmanager fails at a rule or at passing on an alert | [Runbook](runbooks/TelemetryWrong.md) |
| `GatewayRequestLogFailing` | ticket | The Gateway cannot write its request log; requests are still served | [Runbook](runbooks/GatewayRequestLogFailing.md) |
| `GatewayAuditDropping` | ticket | Audit records were lost | [Runbook](runbooks/GatewayAuditDropping.md) |
| `GatewayAuditRotating` | ticket | The audit log rotated more than three times in a day | [Runbook](runbooks/GatewayAuditRotating.md) |
| `GatewayAuthReloadFailed` | ticket | A changed key file could not be loaded; the old keys still apply | [Runbook](runbooks/GatewayAuthReloadFailed.md) |

### Wrong data or a wrong server?

A metric that is gone, frozen or impossible makes a rule silent, or makes it fire for nothing. The `Telemetry` alerts look at the data itself. They open tickets, because the server may be fine. A test compares them with the other rules: a rule that starts to use another vLLM or host metric fails CI until that metric is watched too.

The twin reads the Gateway's request log. Each row has a number, `seq`, that also counts the rows that could not be written. So a full disk is told apart from a quiet or a slow server ([shadow mode](twin_lifecycle.md#watch-the-model)).

What does the Gateway use that nobody watches? This draws every part that Prometheus sees and what depends on it, and lists the gaps:

```bash
python -m monitoring.service_map --url http://127.0.0.1:9090 > map.md
```

Metrics are kept for 7 days. `OPS_METRICS_KEEP=30d bash monitoring/stack.sh start` changes that.

## Grafana Cloud, for the DGX

Thirteen rules in [`cloud_rules.py`](../monitoring/dgx/cloud_rules.py) watch the DGX from outside. Most are the rules above under the same or a similar name, and each links to a runbook. These exist only there:

- `DGXHostDown`, page: the DGX has not answered for 2 minutes. [Runbook](runbooks/DGXHostDown.md)
- `GPUMemoryWillFillIn30m`, warning: over 85% used and still growing. [Runbook](runbooks/GPUMemoryWillFillIn30m.md)
- `GPUClockThrottled`, warning: lower clocks from heat or power for 5 minutes. [Runbook](runbooks/GPUClockThrottled.md)
- `HostCPUSaturated`, ticket: over 90% busy for 15 minutes. [Runbook](runbooks/HostCPUSaturated.md)
- `VLLMTTFTp95High`, warning: first tokens over 5 s for the slowest 5% of requests. [Runbook](runbooks/GatewayTTFTBurn.md)

## Changes, not problems

These open no incident. They go into [incident timelines](incident_lifecycle.md#what-changed-just-before) and onto the Fleet dashboard.

| Alert | Tier | Fires when | |
|---|---|---|---|
| `ServingProcessRestarted` | info | The Gateway or vLLM started again in the last 10 minutes | [How it is used](incident_lifecycle.md#what-changed-just-before) |
| `GatewayConfigurationChanged` | info | The Gateway runs with another configuration, SLO or policy file than 10 minutes ago | [How it is used](incident_lifecycle.md#what-changed-just-before) |

## One fault, one page

- **Alertmanager** holds an alert back when another one explains it. A hung replica silences the stall alerts of the tenants that wait for it. The probe pages only if no other alert is open for the same reason.
- **The notifier** puts the same alert for several tenants into [one incident](incident_lifecycle.md#one-fault-one-incident).

## The synthetic probe

Most alerts on vLLM need user traffic, so a hang at night would wait for the first user. The probe sends one tiny request through the Gateway every 30 seconds:

```bash
python -m monitoring.probe --url http://127.0.0.1:8001 --key-file /run/secrets/probe-key
```

Leave out `--key-file` if the Gateway does not require keys. Give the probe its own tenant with `scopes: [infer, probe]`. Its requests carry `X-Probe: 1`, which keeps them out of the SLO figures, and cost one output token each. Prometheus reads it on port 9410. Do not run it during a GPU measurement that needs an idle server.

## Known gaps

- The first-token rules count only finished requests, so they cannot see one that never starts. The stall and error alerts cover that.
- With `auth: off`, `X-Probe` is accepted from any client, which can keep its own requests out of the SLO figures that way. With `auth: required` it needs a key with the `probe` scope.
- Nothing watches answer quality.
