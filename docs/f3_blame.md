# F3 attribution from a replay window

Run from the repo root with a fitted twinpipe mechanism and one replay window in the existing twinpipe traffic JSONL format. Retain its traffic metadata sidecar.

```bash
python -m twinloop.f3_blame --mechanism runs/fit/mechanism.json --traffic runs/replay-window/traffic.jsonl
```

For each coalition the simulator runs only its requests. Its value is the largest positive difference between a predicted group TTFT p95 and that group's SLO, in seconds. The empty coalition has no modeled load. Four groups produce 16 exact coalition values per load setting. Signed shares add to modeled excess, so a group that lowers the worst excess can have a negative share. If a supplied counterfactual predictor still reports excess with zero groups, the result is NON_LOAD_CAUSE and no tenant blame is reported.

Sensitivity replays the same requests and seed with arrival time divided by 0.9 and 1.1. A changed ranking, including a changed tie, sets LOW_CONFIDENCE. A result labelled OK means that ranking survived this test. This is model attribution under fixed policy and workload assumptions. Existing replay files must supply the four BurstGPT group labels and the model should be validated before operational use.

# F3 v4: who made this tenant slow

```bash
python -m twinloop.f3_incident gateway.jsonl --target AIML=3 --target CSE=5 --max-num-seqs 512
```

It reads the gateway's request log and gives one answer per tenant: `OK`, `SELF`, `NON_LOAD`, `UNSURE`, or the name of the tenant that slowed it down, with the seconds each tenant added. Use `--start` and `--end` (epoch seconds) to cut out the incident. For the live view, pass `--f3-engine configs/f3_engine.json` to `live.live_stream` or `live.signals`, with your server's settings in that file.

- Requests still running when the log is read are missing, because the gateway writes a line when a request ends.
- The server model's constants are for Qwen3-32B-FP8 on one B200. Another model or GPU needs its own.
- Status: not validated. The [54-trial check](evidence/f3_v4_fairness_check.md) is not independent, and the [preregistered test](evidence/f3_v4_prereg.md) has not run. Treat the answer as advice.
- Candidate, not used by the product: when v4 says UNSURE because two teams are busy, [shared blame](evidence/f3_shared_prereg.md) names both.
- **Long incidents:** v4 is made for bursts of seconds. If it sees only the last minutes of a long incident, it nearly always answers `NON_LOAD` (143 of 149 simulated incidents), because it does not know the queue from before. The live view works on such windows. A [candidate v5](evidence/f3_v5_prereg.md) fixes most of this in simulation. A [candidate v6](evidence/f3_v6_prereg.md) also recognises clients that pause before they ask again: right in 431 of 444 simulated incidents of which it judged only the last minutes. It passed its second judge run; the first one failed on a mistake in the test. A [candidate v7](evidence/f3_v7_prereg.md) also finds crowds of clients that grow slowly: right in 329 of 338 new simulated incidents, v6 in 325. The product uses none of them before a DGX test.
- A [second DGX test](evidence/f3_second_prereg.md) with new cases is planned and has not run.
