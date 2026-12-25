# Amendment: GPU tests beside memory that someone else holds

Written on 23 December 2026, before any J7 cell was measured. Tiwari decided it after the GPU had shown 15,324 MiB in use at 0% since 21 December, with no known owner.

**It changes only when a run may start and when it is INVALID. Predictions, cells, seeds, scorers and pass rules stay as they were frozen.** The original gate of 954 MiB and under 5% stays the default for every launcher. This one applies only if `SHARED_BASELINE_MIB` is set, and the run's manifest records it as `shared_baseline_mib`. Results must be reported as "measured beside 15 GB held by another tenant".

**Which tests.** J7 as in the table. J8, J9 and J3 use the same sweep code or server, so the gate, the scorers' memory check and, for J8 and J9, the KV and between-cells checks apply too. The alignment probe, the prefix sweep, J4, J6 and the fault scorecard get the changed start level only; the probes and J6 already refuse memory that moves.

| | Original | With this amendment (J7) |
|---|---|---|
| Start | at most 954 MiB, under 5% use, 4 samples | 15,324 MiB, 400 more or less, under 5% use, 30 samples over 5 minutes |
| KV cache at startup | recorded | must be exactly 443,536 tokens, as in tiers C and E; otherwise the run stops before the first cell |
| Before each cell | server drained | also 2 samples, 5 s apart, under 5% use; otherwise the run stops and is not scored |
| Memory during the cells | another process makes it INVALID | the same, seen as memory that moves by more than 400 MiB, or that differs from an earlier clean sweep of the same server by more than 400 MiB after each run's own starting level is subtracted |

**Changed on 23 December at 10:45 IST, after J7 had started and before any other run:** Tiwari wants no run to be stopped because of somebody else. For every run after J7, use of 5% or more between two cells is written into the manifest as `others_computed`. The sweep runs to its end, and the scorers then refuse it as INVALID. J7 itself still has the old behaviour and stops. What counts as INVALID is the same in both. No J7 latency had been read at that time.

**Why the predictions still apply.** vLLM 0.11.1 reserves 85% of the card's total memory and subtracts only its own use. Memory held before it starts does not make its cache smaller, if it does not change during the start. The check of 443,536 tokens tests this in every run.

**Is 400 MiB a sensible limit?** Four of five earlier sweeps on this host stood at 159,142 MiB in every sample. The fifth, J5, rose to 177,120 MiB: 18 GB of somebody else's. So a clean server does not move at all, and 400 MiB leaves room only for noise. *(25 December 2026: this holds for 2,048 slots. With 512 slots our server grows once by 616 MiB at its first load. The launchers now allow that one step, see [J6](f3_v4_prereg.md).)*

**What this cannot see.** Our container does not list other tenants' processes. If the holder computes during a cell without changing its memory, and stops before the look between two cells, nobody notices. Work that lasts for minutes would be caught between cells; short bursts may not be. Such work makes our latencies longer. That can turn a true PASS of the coverage rule into a FAIL. It can also make the sharpness rule easier to pass, because the bound is divided by the measured value. So a PASS here is weaker than one on a GPU of our own, and a FAIL is not proof against the rule. If the GPU is ever free, one repeat of J7 on it would settle that, reported next to this run and not instead of it.
