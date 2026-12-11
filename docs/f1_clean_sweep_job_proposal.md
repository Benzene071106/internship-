# Proposed extra job for F1 clean confirmation

## Frozen queue check

The frozen queue file `b200/queues/tonight.txt` at `c999da3ad8e2a8ec4796f8d2e614f8f3969f7696` lists `crosscheck`, `openloop`, `gateway-controls`, `gateway` and `repeats`. The list is the same at queue-ready commit `98938c0e343392582533d4bea71d77414874aebb`.

Neither list includes the supported `sweep` job. `repeats` samples the existing four shapes at c=64, 256 and 512. `openloop` uses published sweep baselines. Those jobs do not collect the clean F1 grid.

## Separate job proposal

| Field | Plan |
|---|---|
| Proposed job name | `f1-clean-sweep` |
| Placement | Separate reviewed job after the frozen queue, in a new idle window |
| Workload | Seven closed-loop streaming shapes, seven shape-specific c/KV levels, three repeats per point |
| Planned windows | 147 measurement points. At 30 seconds warmup plus 240 seconds measurement, 11h 01m 30s before startup, drain and preflight time |
| Entry gate | Approved allocation, reviewed serving and scoring revisions, and all idle preflight checks in the preregistration |
| Evidence | Isolated run directory with the full grid manifest, per-request client streaming TTFT, point summaries, GPU and neighbor telemetry, drain and provenance records |
| Operator action | Approve and plan a separate allocation before launching. Use the reviewed loadtest tooling for shape-specific concurrency after the scorer and runner pass fixture checks |

The stock `sweep` job has a fixed shape and concurrency matrix. The shape-specific levels, repeat seeds and collection order for this proposal are defined in the [F1 clean confirmation preregistration](f1_clean_confirmation_protocol.md). The proposal is documentation only.
