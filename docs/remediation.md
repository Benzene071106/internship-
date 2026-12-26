# Repairs that wait for a yes

A runbook tells a person what to type. A remedy types it, after the person has said yes. This is off until you write a catalog.

## Who does what

| Part | May | May not |
|---|---|---|
| Notifier | Offer a remedy, collect approvals, keep the timeline | Run a command |
| A person with an `operator` key | Propose, approve what **someone else** proposed, decline | Approve their own proposal |
| Runner (`python -m incidents.runner`), key scope `runner` | Fetch what is approved, run it, report | Approve, or run anything that is not in its own copy of the catalog |
| Twin (`python -m twinloop advise`) | Say what a limit would probably do, and propose it | Approve or apply. The notifier never calls it. |

Two people are needed only when a person or the twin proposes. When the catalog proposes by itself, because an alert opened, one approval is enough. Set `approvals: 2` on a remedy that should need more.

## Set it up

1. Copy [`configs/remedies.example.yaml`](../configs/remedies.example.yaml), put in your own commands, and give the same file to the notifier and to the runner:

   ```yaml
   # configs/notify.yaml
   keys_file: /etc/ops/notifier-keys     # required: without names there are no approvals
   remedies: configs/remedies.yaml
   ```

2. Make a key for the runner, and start it on the host where the commands work, as a user who may do just that:

   ```bash
   python -m incidents.auth new runner --scope runner --file /etc/ops/notifier-keys
   python -m incidents.runner --key-file ~/.ops-runner-key --catalog configs/remedies.yaml
   ```

3. Try the remedy that only looks (`is-it-answering`) before one that changes something.

## What happens

1. An alert opens an incident. A remedy with `changes: false` runs by itself, and its output goes into the timeline. One with `changes: true` and no parameters is offered in the message.
2. Someone approves: `POST /incidents/{id}/remedies/{n}/approve`. They see the exact commands first, in the message and in `GET /incidents`. `decline` closes it. A proposal and an approval each run out after 30 minutes (`valid_minutes`).
3. The runner compares the commands with its own catalog, and starts. It runs one change at a time, over all incidents, so that two cannot hide each other's effect.
4. It runs `check` until it passes or `check_seconds` are over. If the check never passes, it runs `undo`.
5. The timeline and the message say `done`, `did not help and was undone` or `FAILED`. If the runner never reports, the remedy is `LOST` and a person has to look: **it is never started a second time.**

A command is a list, so there is no shell to trick. Parameters have to match the pattern in the catalog and may not start with `-`. The commands do not get the runner's secrets.

## Ask the twin first

```bash
python -m twinloop advise /var/log/ops/requests.jsonl --gateway /etc/ops/gateway.yaml --by asha \
    --incident <id> --key-file ~/.ops-key
```

It replays the last 5 minutes of the request log on the simulated server, as they were and with a few limits on the heaviest team. If a limit brings the other teams under their targets, also when it is 10% higher or lower, the twin proposes it with its reasons. Someone other than `asha` then approves it on the incident, and `limit-tenant` applies it through the [approved change](twin_lifecycle.md#change-a-policy).

It gives no advice if the log's newest row is over a minute old or rows are missing from the last minutes.

Its verdicts are `REPLAY HELPS`, `REPLAY UNSURE` and `REPLAY DOES NOT HELP`. None of them is the `PASS` of the [checked region](twin_lifecycle.md): a flood is far beyond the loads for which the twin was measured.

**How good is it?** On the logs of 27 real floods on the B200 (18 December) it proposed a limit in 22 and said in 5 that no limit surely helps. In the 27 runs where the team was already limited it proposed nothing. It named the right team in all 54. The simulator's constants came from these same logs, and nobody has applied such a number on a real GPU. So this shows that the advice is sensible, not that it is right.

## Not proven, and left over

- Checked with stand-ins on one machine ([drill](evidence/incident_drill.md)). No remedy has run on the DGX.
- Whoever controls the notifier can invent approvals, but only for commands in the runner's catalog. So keep the catalog short, and leave out what must never happen by accident.
- `restart-gateway` cuts off running answers. A bad `check` passes or fails for the wrong reason, so test it by hand.
