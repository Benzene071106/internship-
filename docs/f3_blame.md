# F3 attribution from a replay window

Run from the repo root with a fitted twinpipe mechanism and one replay window in the existing twinpipe traffic JSONL format. Retain its traffic metadata sidecar.

```bash
python -m twinloop.f3_blame --mechanism runs/fit/mechanism.json --traffic runs/replay-window/traffic.jsonl
```

For each coalition the simulator runs only its requests. Its value is the largest positive difference between a predicted group TTFT p95 and that group's SLO, in seconds. The empty coalition has no modeled load. Four groups produce 16 exact coalition values per load setting. Signed shares add to modeled excess, so a group that lowers the worst excess can have a negative share. If a supplied counterfactual predictor still reports excess with zero groups, the result is NON_LOAD_CAUSE and no tenant blame is reported.

Sensitivity replays the same requests and seed with arrival time divided by 0.9 and 1.1. A changed ranking, including a changed tie, sets LOW_CONFIDENCE. A result labelled OK means that ranking survived this test. This is model attribution under fixed policy and workload assumptions. Existing replay files must supply the four BurstGPT group labels and the model should be validated before operational use.
