# Separate job proposal for F1 clean confirmation

The frozen overnight queue retains its existing crosscheck, openloop, gateway-controls, gateway and repeats jobs. Run the separate `f1-clean-sweep` job only in an approved clean allocation. The job collects evidence and performs no F1 scoring.

| Field | Plan |
|---|---|
| Required Tier A | Three new streaming, closed-loop shapes (384:96, 896:192, 1536:320) at 0.5, 0.75, 1.0, 1.5, 2.0 times KV capacity, with seeds 7 and 19 |
| Time | 30 cells × (30 s warmup + 240 s measurement) = 2 h 15 min before server startup and drains |
| Optional Tier B | Historical anchors and seed 43, after Tier A, in a clean allocation |
| Idle gate | Memory ≤954 MiB and utilization <5% on three samples five seconds apart |
| Server | Dedicated approved max_num_seqs, 8192-token batch budget, length 4096, GPU memory fraction 0.85 |
| Evidence | Source commit, isolated grid manifest, new startup KV token count, per-cell commands and raw client TTFT, point CSV, GPU/neighbour samples, and drain status |

The published 11 December dry-run startup reported **477,504 KV tokens** with max_num_seqs=512. Applying the preregistered rounding gives these planning levels:

| Shape | KV sequence capacity | 0.5 | 0.75 | 1.0 | 1.5 | 2.0 |
|---|---:|---:|---:|---:|---:|---:|
| 384:96 | 994.800 | 497 | 746 | 995 | 1492 | 1990 |
| 896:192 | 438.882 | 219 | 329 | 439 | 658 | 878 |
| 1536:320 | 257.276 | 129 | 193 | 257 | 386 | 515 |

At that token count Tier A needs max_num_seqs ≥1990. Increasing the sequence limit can change actual startup capacity. Recompute the full schedule against the new startup log and stop before measurement if a cell exceeds the approved limit. Tier A must be complete before any scoring. See the [preregistration](f1_clean_confirmation_protocol.md) for the one confirmation verdict.
