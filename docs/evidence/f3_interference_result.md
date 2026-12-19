# F3 interference matrix on the B200: result

**Verdict: FAIL** under the [preregistered rule](f3_interference_prereg.md), run and scored once on 19 December 2026. Rise and solo TTFT p95 values are MEASURED unless marked MODELED. Launcher, runner and scorer at commit `6d933d73`, Qwen3-32B-FP8 on vLLM 0.11.1, one B200, idle gate 936 MiB and 0% before and after. 42 coalition trials (7 coalitions, floods 100 and 300, 3 repeats), every tenant at 100% served, run manifest `completed`.

## The three conditions

| Condition | Flood 100 | Flood 300 |
|---|---|---|
| 1. Same top aggressor for victim AIML (measured CSE, modeled CSE) | pass | pass |
| 2. Modeled AIML rise from CSE within 0.5 to 2.0 times the measured rise | pass, ratio 0.681 | **fail, ratio 0.297** |
| 3. Same top aggressor for victim OPS (measured CSE, modeled CSE) | pass | pass |

The verdict is FAIL because condition 2 failed at flood 300. Who hurts whom was right in every checked cell; how much was wrong at the heavy flood.

## Rise in the victim's TTFT p95 caused by each aggressor, seconds

| Flood | Victim | Aggressor | Measured | Modeled |
|---:|---|---|---:|---:|
| 100 | AIML | CSE | 2.00 | 1.36 |
| 100 | AIML | OPS | -0.04 | 0.07 |
| 100 | OPS | CSE | 3.04 | 3.42 |
| 100 | OPS | AIML | 0.84 | 2.02 |
| 300 | AIML | CSE | 15.09 | 4.48 |
| 300 | AIML | OPS | -0.54 | 0.69 |
| 300 | OPS | CSE | 14.74 | 4.08 |
| 300 | OPS | AIML | 1.66 | 1.18 |

## Solo TTFT p95, seconds (diagnostic)

| Flood | AIML measured / modeled | CSE measured / modeled | OPS measured / modeled |
|---:|---|---|---|
| 100 | 2.01 / 4.11 | 1.57 / 4.95 | 0.05 / 1.01 |
| 300 | 2.32 / 4.11 | 16.10 / 6.12 | 0.05 / 1.01 |

## Reading it

- At flood 100 the modeled solo levels are about twice the measured ones for AIML and three times for CSE, the same over-prediction at light load seen in the [F1 clean confirmation](f1_clean_confirmation.md). The rises are in range because the errors partly cancel. [Guessing]
- At flood 300 the model under-predicts a saturated burst: CSE alone measured 16.10 s against 6.12 s modeled, and the AIML rise from CSE 15.09 s against 4.48 s. The mechanism was fitted on closed-loop sweeps; this is open-loop burst overload, outside what it was fitted on. [Likely]
- The mechanism id differs from the earlier known-answer run (`mech-14a40585db` there, `mech-c8d3a783e6` here). Both fit the historical sweep at `13158109`; the cause of the difference was not investigated.
- The FAIL stands. Refitting or loosening the band after seeing these numbers would not be a test. A changed method needs its own preregistration and fresh floods.

Raw results are on the DGX only: `coalitions.json` and the verdict JSON (sha256 prefix `9b1418a3773e75bffd03a9e05933879d`) in `~/sweeps/dgx-f3-coalitions-20261219T055636Z-U8RgWv`, plus the archive zip next to it. They have not been pushed.
