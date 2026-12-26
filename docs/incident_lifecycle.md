# Incident lifecycle

The notifier stores every incident in a SQLite file: `state` in its YAML, default `out/incidents.sqlite`. After a restart it reloads open incidents with their IDs, acknowledgements, assignees and timelines. It also remembers an incident that someone resolved while its alert was still firing, so the next webhook does not open a second one. Set `state: null` to keep incidents in memory only.

The store never blocks alerts. If a write fails, the notifier carries on from memory, counts the failure in `incident_store_failures_total` and writes the row again with the next change. If the file cannot be read at start-up, it is renamed to `<name>.unreadable-<time>` and the notifier starts empty. Run one notifier per file. [Backup and restore](data.md#backup-and-restore). An alert is stored before Alertmanager gets its answer, so a crash cannot lose one.

Configure `escalate_after_s` (default 300) and `postmortems` (default `out/postmortems`) in the notifier YAML. Scrape its `/metrics` for acknowledgement time, resolution time, and open incidents.

## One fault, one incident

A fault usually hits every tenant at once. When the same alert fires for another tenant within 10 minutes of the first (`join_minutes` in the YAML, 0 to turn it off), the tenant joins the open incident: it is listed in the message, in `groups` and in the timeline, and nobody is paged again. The incident resolves when all of its tenants have recovered. A tenant whose trouble starts later opens its own incident, so a second fault cannot hide behind the first. Within those 10 minutes it can, which is the price of fewer pages.

### Different alerts, one cause

With `link_causes: true` the notifier also links *different* alerts. If `GatewayDown` is open and `GatewayServerErrors` fires, the second one gets its own incident, but its message is held back and says which incident probably explains it. The table of causes is `CAUSES` in [`notify.py`](../incidents/notify.py). It is off by default, because holding back a page is a risk:

- Only an alert that starts within 15 minutes of its cause is held back.
- It waits as long as the cause is open, so whoever has the cause has to look at both. If it is still firing 2 minutes after the cause was resolved, it pages.
- `GET /incidents` always shows it, with `cause`.

## Messages that do not get through

Each channel is tried on its own, so a dead Slack does not delay a phone. What fails is tried again every minute (`retry_seconds`), also after a restart, until the channel has the last message about every incident. A channel that was away gets the present state, not a pile of old messages. `NotifierPageUndelivered` pages if this takes 3 minutes ([runbook](runbooks/NotifierUndelivered.md)). A crash in the moment between sending a message and noting it can still send that one twice.

## Jira

One issue for each incident, with a comment at each step. Everything is off until you add the channel.

```yaml
channels:
  - {type: jira, site: https://example.atlassian.net, project: OPS, user_env: OPS_JIRA_USER, token_env: OPS_JIRA_TOKEN, done_transition: Done}
```

Leave out `user_env` for Jira Data Center, which takes a personal access token. The issue has the label `ops-<incident id>`. The notifier searches for it before it creates one, so a retry does not make a second. Without `done_transition` the issue stays open for a person to close. `--test` never creates an issue. **Tried on a stand-in only, never on a real Jira.**

## Reports

```bash
python -m incidents.report --config configs/notify.yaml --days 28
```

It lists pages and tickets, times to acknowledge and to resolve, alerts that repeat, pages for each person and outside the agreed hours, repairs, and postmortems that are overdue. A page that is resolved gets a postmortem draft. Send `{"note": "<link>"}` to the incident's `review` endpoint once a person has written it.

[Repairs that wait for a yes](remediation.md) are a page of their own.

## What changed just before

Many incidents follow a change. When the Gateway or vLLM restarts, or the Gateway starts with a different configuration, SLO or policy file, a rule with the label `kind: change` fires. It opens no incident. The notifier writes the change into the timeline of every incident that is open or opens in the next 30 minutes, and into the first message under "Shortly before". The Fleet dashboard marks it on every panel.

Report other changes the same way, for example from a deploy script:

```bash
amtool --alertmanager.url=http://127.0.0.1:9093 alert add Deploy kind=change severity=info --annotation=summary="vLLM 0.11.1 -> 0.11.2"
```

A change that happened shortly before an incident is a clue, not a cause. Changes that came before a restart of the notifier are forgotten.

## Who may call the API

`/healthz` and `/metrics` are open. Everything else needs a key once `keys_file` is set in the notifier YAML:

```bash
python -m incidents.auth new asha --file /etc/ops/notifier-keys                          # a person
python -m incidents.auth new alertmanager --scope alerts --file /etc/ops/notifier-keys   # Alertmanager
```

Each command prints a key once and stores only its digest. An `alerts` key can post alerts and nothing else. An `operator` key can read and act on incidents, and its name goes into the timeline, whatever the request says in `who`. A `runner` key can only fetch and report [approved repairs](remediation.md). Removing a line revokes that key at the next request. If the changed file is invalid, the previous keys stay in force.

Give Alertmanager its key in a file:

```yaml
receivers:
  - name: incidents
    webhook_configs:
      - url: http://127.0.0.1:8010/alerts
        http_config:
          authorization: {credentials_file: /run/secrets/notifier_key}
```

**If that key is wrong, alerts are rejected and nobody is told by the notifier.** `NotifierRejectingAlerts` shows it in Prometheus and Grafana, but its message would take the same broken path. Send a test alert after every key change, and keep the Watchdog heartbeat on a different receiver.

Without `keys_file` the notifier trusts its callers. It then refuses to listen on anything but loopback, unless the YAML says `auth: "off"`.

### Sign-in with an identity provider

With an [`oidc` block](oidc.md#configuration) in the notifier YAML, people can use their access token instead of a key. `keys_file` stays necessary, because Alertmanager signs in with a key. Incidents name every tenant, so the token's tenant has to map to `"-"`. A `viewer` may read incidents. An `operator` or `admin` may also act on them, under the name that the provider gives.

## Silences

Alertmanager has no sign-in and forgets a silence after some days. Set `alertmanager_url: http://127.0.0.1:9093` in the notifier YAML, and the notifier looks every 30 seconds and writes new and ended silences to its [audit log](authentication.md#authentication-audit-and-file-backed-secrets). The name in it is the one that the person typed in Alertmanager, so it proves nothing. A silence that starts and ends while the notifier is down is missed.

## Using it

Read IDs from `GET /incidents`. Send `{"who":"operator"}` (not needed with a key) to the incident’s `ack` or `assign` endpoint. For `resolve`, also supply `note` with observed facts. Alertmanager can resolve an incident after all tracked alerts clear.

Run `python scripts/drills.py --drills 1` with Prometheus and Alertmanager on PATH for the quick CPU smoke. Omit `--drills` for all six faults. Choose a fresh `--out` path for another run. The drill harness uses synthetic alert rules and a mock metrics exporter process.
