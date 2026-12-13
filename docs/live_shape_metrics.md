# Live shape metrics

Successful gateway completions update two per-group, probe-labelled token
histograms from upstream usage, a completion counter, and an exact joint
shape counter. A joint shape pairs the upstream prompt count with the
explicit requested output cap. The actual completion length can differ
from that cap. The request log format is unchanged.

The gateway keeps up to 64 distinct exact shapes per process. Further
shapes increment an overflow label. A window containing overflow, missing
requested caps or usage, resets, or unreconciled completion counts has an
unknown shape mix. The reader never pairs marginal histograms or uses
their bucket edges to guess exact request shapes.

Live frames include per-group completions, exact shape mixes, and the
non-probe in-flight gauge at scrape time. With reviewed serving and model
inputs, F2 evaluates the observed shape and current aggregate concurrency.
The existing F2 model handles an unsupported shape or mixture as UNKNOWN.
F3 uses measured per-group completion counts as the workload, with uniform
arrivals within the window because the scrape has no arrival timestamps.
Its output is modeled attribution. It remains null if the evidence or
mechanism is missing, no simulated excess is attributable, or the window
exceeds 1,024 completions. A coalition's lookup table only covers
concurrency that its request count can reach. Attribution has half a
window to finish. A late result is omitted from that frame and cannot
be carried forward.

From the repo root, supply the reviewed JSON files and a fresh output path:

```sh
python -m live.live_stream --gateway http://127.0.0.1:8001 \
  --vllm http://127.0.0.1:8000 --window 10 --out live/metrics.jsonl \
  --f2-serving serving.json --audit live/audit.sqlite --f3-mechanism mechanism.json
```

The [two-minute capture](live_shape_sample.jsonl) uses the real gateway
and the #48 laptop stress mock. Its F3 mechanism is synthetic and
deliberately over-SLO, so the capture demonstrates populated model
outputs. It supplies no hardware or F1 approval evidence.

## Laptop overhead smoke

The existing 200-request streaming smoke ran eight waves per revision
(1,600 requests per path), alternating before/after/after/before.
Both revisions used the same in-process mock, client, and gateway setup.
The new metrics saw an explicit output cap and real mock usage.

| Per-request measure | Before | After | After minus before |
|---|---:|---:|---:|
| Gateway-path CPU ms | 0.95347 | 0.96208 | +0.00861 |
| Direct-adjusted CPU ms | 0.46828 | 0.46048 | -0.00780 |
| Direct-adjusted batch wall ms | 0.37358 | 0.31308 | -0.06051 |

Values are medians per request over the smoke waves. Process CPU includes
the mock and client. The direct-adjusted measurements are sensitive to
scheduler and connection noise, so this smoke does not establish a speedup.
