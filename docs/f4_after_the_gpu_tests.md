# F4 after J3 and J6: what to do with each result

Status: 24 December 2026, written before J3 and J6 have run. Neither rule has a GPU pass today, so both are off.

Three more tests are ready: [slow rises, calm and stalls](evidence/f4_trouble_prereg.md), [the setting below on real vLLM](evidence/late_probe_prereg.md) and [the worst case](f4_worst_case.md).

F4 has two rules for two kinds of trouble. One can pass while the other fails.

| Rule | Sees | Warning | Test |
|---|---|---|---|
| [v3](f4_v3.md) | a KV cache that is filling | about half a minute | [J3](f4_j3_plan.md) |
| [v4](f4_v4.md) | a request that will wait too long behind others | up to about 3 s | [J6](f4_v4.md#3-the-blind-test-set-before-j6-has-run) |

A repaired version of both, [v5](f4_v5.md), is judged on the same runs after them, with its own pass marks.

## Score, once each

```bash
python3 -m forecast.j3 score ~/sweeps/j3-<commit> --json-out ~/f4_j3_score.json
python3 -m forecast.burst j6 ~/sweeps/dgx-f3-coalitions-<run>/coalitions/f3_cases.jsonl
```

Copy the output into the page of the rule, whatever it says. No constant changes after that, and no second try on the same data.

## J3, for v3

| Result | Do |
|---|---|
| **PASS** | In `live/live_stream.py`, change the evidence text to "measured on the DGX in J3". Add `forecast.yml` to `rule_files` in `monitoring/prometheus.yml`. Keep the severity at `info`: it still failed three simulated tests on other traffic. Page nobody until it has run beside real traffic. |
| **FAIL** | Change the evidence text to "failed on the DGX in J3". Leave `forecast.yml` unloaded. The SLO burn alerts stay the only ones that page. |
| **No verdict or not valid** | Change nothing. Run J3 again on a quiet GPU. |

## J6, for v4

| Result | Do |
|---|---|
| **PASS** | Turn on `late_warning` below, without `refuse`. After a week, score the log. |
| **FAIL** | Leave it off. If flags were wrong because the server was faster than assumed, a new speed is a new version and needs a new test. |
| **NO VERDICT or INVALID** | Leave it off. The setting without `refuse` changes no answer, so it may still be used to collect data. |

## The setting

Off by default. Add this to `gateway.yaml` and restart:

```yaml
late_warning:
  target_s: 3.0               # first token within this time
  seconds_per_token: 0.00005  # best case for Qwen3-32B-FP8 on one B200; not valid for another model or GPU
  refuse: false
```

The request log gets `expected_wait_s`. The metric `gateway_expected_late_total` counts the requests expected to be late, by group. Nothing else changes. Then:

```bash
python -m forecast.burst_log logs/gateway.jsonl --target 3
```

This prints how many flags were right and how many late requests were found, for the first wave of each burst only. Use the marks of J6: at least 95% right, at least 70% found.

## Refusing: think twice

With `refuse: true`, a request that is expected to miss the target gets a 503 with `Retry-After` at once, unless it is alone at the server. **SIMULATED** with `python scripts/late_sim.py`, on the bursts of the [fair queue](fair_queue.md), with nobody trying again:

| Burst | Requests | Refused | In time, off | In time, refusing | TTFT p95 of those served, off / refusing |
|---|---:|---:|---:|---:|---:|
| 600 ordinary chats | 640 | 335 | 209 | 257 | 15.4 s / 3.3 s |
| 60 long prompts | 100 | 49 | 31 | 41 | 8.9 s / 3.3 s |
| 700 long answers | 740 | 0 | 512 | 512 | 37.8 s / 37.8 s |

**Half of the requests are refused so that 7 to 10 in 100 more are in time**, when nothing follows the burst. With ordinary chats that keep coming, the gain is larger: 15% more requests in time in the plan of [the test for the DGX](evidence/late_probe_prereg.md), also SIMULATED. It does nothing against long answers, which fill the server's request slots: the rule counts prompts only. Clients that try again at once would make it worse. A refusal counts as a server error, so it uses the error budget and can page (`monitoring/rules/availability.yml`). That is meant: a refused user was not served.

Turn it on only after J6 and the "refusing" part of [the test for the DGX](evidence/late_probe_prereg.md) passed, the log report meets the marks, and somebody has decided that a quick refusal is better than a late answer.

## Limits

- No GPU has run this setting. J6 tests the rule on logged first-token times, with exact prompt sizes. [The late-warning test](evidence/late_probe_prereg.md) runs the setting itself.
- The Gateway estimates prompt sizes at four characters per token. English has about 4.6, so the rule counts too much and warns too often. Hindi is undercounted, so late requests are missed. `learn_tokens: true` corrects this from finished requests; it is [not judged yet](f4_v5.md).
- A prompt that vLLM has in its prefix cache costs almost nothing but is counted in full. With long shared prompts the rule warns too often.
- One count per Gateway process, starting at zero after a restart. Several replicas are taken as sharing the work equally, also when one is down.
- It cannot be combined with `fair_queue`, which changes the order. The Gateway refuses to start with both.
