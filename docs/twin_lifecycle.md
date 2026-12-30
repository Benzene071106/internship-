# Policies, approval and the life of the server model

This is the part of Phase 2 that needs no GPU: items 2.14 to 2.17 and 2.35 to 2.42 of [the plan](phase2_gpu_queue.md). The plan names the two groups but not the single items, so the split below is a reading of it.

| Item | What it is | Where |
|---|---|---|
| 2.14 | Simulate several teams behind a Gateway policy | `twinloop/policy_sim.py` |
| 2.15 | Compare policies on the same traffic | `twinloop/policy_sim.py` |
| 2.16 | Approval by a second person | `twinloop/policy_changes.py` |
| 2.17 | Apply and roll back | `twinloop/policy_changes.py` |
| 2.35 | Register of model versions with their evidence | `twinloop/models.py` |
| 2.36 | Drift detection | `twinloop/drift.py` |
| 2.37 | Recalibration | `twinloop/models.py` |
| 2.38 | Confidence shown with every answer | `twinloop/studio.py` |
| 2.39 | No answer outside the measured region, for another server, or from a drifted model | `policy_sim.py`, `studio.py` |
| 2.40 | Shadow mode | `twinloop/shadow.py` |
| 2.41 | History of every decision | `twinloop/audit.py`, `python -m twinloop history` |
| 2.42 | Digital Twin Studio | `console/studio.py` |

## Change a policy

A policy is `group_limits` and `fair_queue` in gateway.yaml. Describe the teams and the policies to try in a [scenario](../configs/scenarios/batch_flood.yaml).

```bash
python -m twinloop compare scenario.yaml --gateway gateway.yaml
python -m twinloop change propose scenario.yaml "cap 40" --gateway gateway.yaml --by asha
python -m twinloop change approve 1 --by ravi
python -m twinloop change apply 1 --gateway gateway.yaml --by ravi      # then restart the Gateway
python -m twinloop change rollback 1 --gateway gateway.yaml --by ravi --reason "tutor got slower"
```

During an incident, `python -m twinloop advise requests.jsonl --gateway gateway.yaml --by asha --incident <id> --key-file KEY` finds a limit by replaying the last minutes and [asks for the approval on the incident](remediation.md#ask-the-twin-first).

- The proposer cannot approve. A verdict other than `PASS (provisional)` needs a written reason.
- `apply` stops if the policy in gateway.yaml is no longer the one that was compared, or if the Gateway's own loader refuses the new file.
- Only the two settings are rewritten. Rolling back therefore never brings back a key that was revoked meanwhile.
- The same steps up to approval are in the Console under Twin Studio. An operator may propose, only an admin may approve. The Console never writes gateway.yaml. Set `CONSOLE_GATEWAY_CONFIG` to the file so that it knows today's policy, and give the command line the same history file with `--audit` (`CONSOLE_AUDIT` in the Console).

## Watch the model

```bash
python -m twinloop model register --evidence docs/evidence/engine_sim_prereg.md --by asha
python -m twinloop model activate <version> --by ravi
python -m twinloop shadow requests.jsonl          # exit status 3 means drift
python -m twinloop model refit requests.jsonl     # later half of the log judges the fit on the earlier half
python -m twinloop model activate <new version> --by ravi
python -m twinloop model rollback --by ravi --reason "..."
```

Shadow mode replays the real arrivals and lengths of the Gateway's log on the simulated server and compares the first-token p95. A busier day is therefore not drift; a slower server is. The thresholds are in [`configs/twin_lifecycle.yaml`](../configs/twin_lifecycle.yaml) and are placeholders. Lost log rows are not drift either: a window for which the log has a hole is not judged, and the command says so on the error stream. In a simulation with a server that is exactly like the model and a disk that loses 50% or 80% of the rows, shadow mode reported drift in 8 of 8 cases before this, and in none now ([test](../tests/test_telemetry.py)). Logs from before `seq` was added can show unreadable lines, but not lost rows. On drift the Studio stops giving numbers and a proposal for a new sweep is written. **Nothing starts GPU work:** every line of the proposal is a comment, for a person to act on.

A refit finds one number, how much faster or slower every step is. It can be activated only if it beat the version in use on later traffic.

## Checked on real B200 logs

`python scripts/twin_software_check.py` uses the MEASURED [fairness runs of 18 December](evidence/dgx_fairness_distinct.md). **Not an independent test:** the server model's constants came from these same logs.

| CSE flood, requests/s | Policy | AI tutor first token p95, B200 | Simulated | CSE served, B200 | Simulated |
|---:|---|---:|---:|---:|---:|
| 100 | none | 4.22 s | 3.01 s | 100% | 100% |
| 100 | cap 16 | 1.95 s | 2.27 s | 8.0% | 8.0% |
| 150 | none | 4.69 s | 4.58 s | 100% | 100% |
| 150 | cap 16 | 2.20 s | 2.25 s | 5.3% | 5.3% |
| 300 | none | 16.73 s | 17.63 s | 100% | 100% |
| 300 | cap 16 | 2.09 s | 1.31 s | 2.7% | 2.7% |

The simulation picked the better policy for the AIML team in 9 of 9 comparisons. Its median error was 9.3% without a policy and 27.1% with the cap.

| Model given to shadow mode | Verdict | Median error | After a refit, on later windows |
|---|---|---:|---:|
| as reviewed | OK | 7.3% | - |
| every step made 0.6 times as long | DRIFT | 43.8% | 12.3% |
| every step made 1.5 times as long | DRIFT | 62.2% | 10.6% |

A [second reading of the F3 tests](evidence/policy_mix_prereg.md) will compare the simulation with fresh B200 measurements of several teams. Its predictions and pass marks were published before those tests ran. Shadow mode will be checked on the log of the [worst-case test](evidence/shadow_worst_case_prereg.md).

Limits between "shut out" and "no limit", and the fair queue, have [their own plan](evidence/policy_limits_prereg.md). Its rehearsal found that the fair queue alone may not protect a team when another one fills every slot of the server with long answers. A limit below the number of slots beside the queue closes that gap in the simulation.

## Limits

- No mix of teams and no fair queue has been compared with a GPU in a test planned beforehand, so the best verdict is `PASS (provisional)`. The latency margins were calibrated on one team at a time.
- Simulated teams send at random at a steady rate, with one prompt and answer length each, and one completion per request. A team tries again after a 429 only if the scenario gives it `retries` and `retry_s`; the wait then counts from the first try.
- Close to capacity the prediction is very sensitive: a server 2% slower than the model can change the p95 by a quarter or more.
- Per-minute limits are simulated with the Gateway's own code when the scenario gives a team `requests_per_minute` or `tokens_per_minute`, assuming that answers use their full token limit. A bucket holds a whole minute's allowance, so a burst passes at once: in one simulated flood of long answers a limit of 128 requests at a time kept the other team's p95 at 0.14 s, and 300 requests per minute left it at 32 s. Neither this nor retries has been compared with a GPU. Daily token budgets are not simulated.
- A fair queue under extreme overload gets `UNKNOWN`, because simulating it takes minutes.
- On the command line `--by` is whatever the person types. In the Console it is the key or the signed-in person, but somebody with two keys can still approve an own proposal.
- Shadow mode does not judge windows in which the server was more than 80% full. Clients that wait for an answer slow down with the server, and a replay of that is not reliable: a good model looked drifted. Drift that shows only under overload stays invisible.
- Shadow mode reads one replica's log and needs moments without traffic to split it. It runs when somebody or a scheduler starts it.
- On Kubernetes gateway.yaml is a ConfigMap, so `apply` does not work there: change the manifest instead.
