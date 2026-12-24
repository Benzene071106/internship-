# Incident lifecycle

The notifier stores every incident in a SQLite file: `state` in its YAML, default `out/incidents.sqlite`. After a restart it reloads open incidents with their IDs, acknowledgements, assignees and timelines. It also remembers an incident that someone resolved while its alert was still firing, so the next webhook does not open a second one. Set `state: null` to keep incidents in memory only.

The store never blocks alerts. If a write fails, the notifier carries on from memory, counts the failure in `incident_store_failures_total` and writes the row again with the next change. If the file cannot be read at start-up, it is renamed to `<name>.unreadable-<time>` and the notifier starts empty. Run one notifier per file. [Backup and restore](data.md#backup-and-restore). A crash between storing an incident and sending its message loses that message, and the reminder or the acknowledgement deadline then covers it.

Configure `escalate_after_s` (default 300) and `postmortems` (default `out/postmortems`) in the notifier YAML. Scrape its `/metrics` for acknowledgement time, resolution time, and open incidents.

## One fault, one incident

A fault usually hits every tenant at once. When the same alert fires for another tenant within 10 minutes of the first (`join_minutes` in the YAML, 0 to turn it off), the tenant joins the open incident: it is listed in the message, in `groups` and in the timeline, and nobody is paged again. The incident resolves when all of its tenants have recovered. A tenant whose trouble starts later opens its own incident, so a second fault cannot hide behind the first. Within those 10 minutes it can, which is the price of fewer pages.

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

Each command prints a key once and stores only its digest. An `alerts` key can post alerts and nothing else. An `operator` key can read and act on incidents, and its name goes into the timeline, whatever the request says in `who`. Removing a line revokes that key at the next request. If the changed file is invalid, the previous keys stay in force.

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
