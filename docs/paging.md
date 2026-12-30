# Make a page reach a phone

An alert that nobody hears is not an alert. This takes about 15 minutes and needs two people with phones. Until it is done, the [readiness checklist](readiness.md) says so.

## 1. A phone

The notifier can post to [ntfy](https://ntfy.sh), Slack, Teams, Discord, or e-mail. ntfy is the quickest, because it needs no account:

1. Install the ntfy app and subscribe to a topic with a long random name, such as the output of `python -c "import secrets; print('ops-' + secrets.token_urlsafe(24))"`. **The name is the password.** Anyone who knows it can read and send messages.
2. Allow the app to break through Do Not Disturb for messages of the highest priority.
3. Put the topic's address in a private file, not in the repository:

   ```bash
   install -m 600 /dev/null ~/.ops-phone && nano ~/.ops-phone     # https://ntfy.sh/<topic>
   export OPS_PHONE_URL_FILE=~/.ops-phone
   ```

4. Add it to `configs/notify.yaml`:

   ```yaml
   channels:
     - {type: file, path: out/notifications.jsonl}
     - {type: webhook, style: ntfy, url_env: OPS_PHONE_URL, when: page}
   ```

5. Send a test page. The phone must ring:

   ```bash
   python -m incidents.notify --config configs/notify.yaml --test
   ```

The public ntfy server sees the alert names, tenant names and summaries. If that is not acceptable, run your own server and use its address.

## 2. A second person

`when` decides which incidents a channel hears about:

| `when` | Messages |
|---|---|
| `always` (default) | Every incident |
| `page` | Pages only. Tickets do not ring the phone. |
| `unacknowledged` | Only pages that nobody acknowledged within `escalate_after_s` (5 minutes by default) |

For two people who take turns, use a schedule. Copy [`oncall.example.yaml`](../configs/oncall.example.yaml), and give each person a channel:

```yaml
oncall: configs/oncall.yaml
channels:
  - {type: webhook, style: ntfy, url_env: OPS_PHONE_A_URL, person: person-a}
  - {type: webhook, style: ntfy, url_env: OPS_PHONE_B_URL, person: person-b}
```

A person's channel rings only for a page, and only when it is that person's turn. A name without a channel is refused at the start. Without a schedule, give the second person a topic of their own with `when: unacknowledged`. Tickets have their own message limit, so many of them cannot hold back a page.

## 3. An alarm for when the monitoring dies

If Prometheus, Alertmanager or the whole host dies, no alert can say so. The `Watchdog` alert fires all the time and is sent to an outside service every 5 minutes. That service raises the alarm when the messages stop.

1. Create a check at a service such as healthchecks.io, with a period of 5 minutes and a grace time of 10. Give it a way to reach your phone that does not use this notifier.
2. Put its ping address in a private file, and start the stack with it:

   ```bash
   export OPS_HC_URL_FILE=~/.ops-heartbeat
   bash monitoring/stack.sh start
   ```

3. Stop Alertmanager for 20 minutes. The service must call you.

## 4. Prove it, and keep the proof

Do this once now, and again after every change to the notifier, a key or a phone:

| Step | Expected | Seen (date, time, by whom) |
|---|---|---|
| `--test` | The first phone rings | |
| Pause the Gateway for 5 minutes | `GatewayDown` rings the first phone within 3 minutes | |
| Acknowledge nothing | The second phone rings 5 minutes later | |
| Start the Gateway again | Both phones get "resolved" | |
| Stop Alertmanager for 20 minutes | The heartbeat service calls | |

Copy the filled table into the pull request or the incident log. A test on one phone on one day does not prove that the next page arrives, so repeat it every month.
