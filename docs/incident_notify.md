# Incident notifications

`incidents.notify` receives Alertmanager webhooks on `127.0.0.1:8010/alerts`
(the URL already in `monitoring/alertmanager.yml`), groups alerts into
incidents and sends a message when an incident:

| Event | When |
| --- | --- |
| INCIDENT OPEN | the first firing alert with that name; other tenants that follow within 10 minutes [join it](incident_lifecycle.md#one-fault-one-incident) |
| INCIDENT ESCALATED | a later alert for the same incident has a higher severity (ticket -> page) |
| INCIDENT STILL OPEN | it is still firing after `reminder_minutes` (default 60) |
| RESOLVED | every alert in the incident has resolved; the message gives the duration |

`Watchdog` (the heartbeat alert) never opens an incident.

## Channels

| Type | Works with | Secret |
| --- | --- | --- |
| `file` | local JSONL record (`out/notifications.jsonl`) | none |
| `webhook` | A phone through ntfy (`style: ntfy`, [setup](paging.md)), Slack, Microsoft Teams (`style: slack`), Discord (`style: discord`), any JSON receiver (`style: generic`) | URL in the env var named by `url_env` |
| `email` | any SMTP server (Gmail with an app password, Outlook, campus SMTP) | user and password in env vars named by `user_env`, `password_env` |

Any channel can have `when: page` or `when: unacknowledged`, so that a phone rings only for pages, or only if nobody reacts. [Details](paging.md#2-a-second-person)

The config file only names environment variables; `load_config` refuses a
config containing `password`, `url` or `token`. Keep your real config at
`configs/notify.yaml` (gitignored); start from `configs/notify.example.yaml`.

A real Slack and Jira, step by step: [setup and drill](connect_slack_jira.md).

## Run

```sh
cp configs/notify.example.yaml configs/notify.yaml   # edit channels
export OPS_NOTIFY_WEBHOOK_URL=...                     # only for the channels you enable
python -m incidents.notify --config configs/notify.yaml --test   # one test message per channel; exit 1 if any failed
python -m incidents.notify --config configs/notify.yaml          # serve on 127.0.0.1:8010
```

`GET /incidents` lists open incidents and the count of failed deliveries;
`GET /healthz` returns `ok`.

## Safety

- Out of band: Alertmanager calls it; it never sits in the request path.
- Intake answers at once; sending runs in the background with a 5 s (webhook)
  or 10 s (email) timeout and 3 attempts. A failing channel is logged and
  counted, never crashes intake.
- At most `max_per_minute` messages (default 10) for pages, and as many for
  everything else. The rest are counted and mentioned in the next message, so
  an alert storm cannot flood a phone and tickets cannot hold back a page.
- No new dependencies: aiohttp and PyYAML are already required; email uses the
  standard library.
