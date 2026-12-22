# Open-loop preregistration: does F1 hold when users arrive at random?

Written and committed before any tier G cell was run or read. Predictions are MODELED, collected values will be MEASURED. The test is scored once. Nothing here changes after a tier G value is read. A failure stands.

## Why

Every F1 and F2 test so far kept a fixed number of requests in flight: when one finishes, the next starts at once (closed loop). Real users do not wait for each other. They arrive at random (open loop). Using closed-loop curves for real traffic is the largest untested assumption in the twin.

## What is tested

F1 takes a number of requests in flight. An operator knows requests per second. The only link that the closed-loop data offers is this: find the number in flight at which the server reached that many requests per second in the historical sweep, and ask F1 about that number.

- **Shapes:** the four that F1 was fitted on, (256, 64), (256, 512), (2048, 64) and (2048, 512). Any error then comes from the arrivals, not from a new shape.
- **Rates:** 0.2, 0.4, 0.6, 0.8 and 0.9 times the highest closed-loop throughput of each shape (27.25, 12.43, 5.04 and 3.21 requests per second), as a Poisson process.
- **Model:** the frozen F1 lock, no refitting. The conversion is `in_flight()` in `scripts/open_loop_score.py`.

## Verdict

**PASS** if the median error of TTFT p95 over the 20 cells is at most 30%, the bar of every F1 test. Otherwise **FAIL**.

`python scripts/open_loop_score.py <sweepdir> --json-out <sweepdir>/open_loop_score.json` runs once, after the manifest says `COMPLETE`. For information it also reports how many cells were predicted too low, and the median of predicted over measured at each rate.

## What I expect

A **FAIL, with predictions several times too high.** In a closed loop with equal output lengths, many requests finish together, and their successors all queue for prefill together. Random arrivals spread that work out, so the first token should come much sooner below saturation. At 0.9 of the maximum the gap should be smaller, and the direction could turn.

If that is right, F1 and F2 warn too much about real traffic. That would be safe, but not useful, and the results page must say so.

## Sealed cells

Two more shapes run in the same session: (1024, 256) at up to 5.71 requests per second and (512, 128) at up to 11.43, with the same five fractions of an estimated maximum (6.35 and 12.70). **Nobody opens these ten cells now.** They are the test set for a model of random arrivals that will be fitted on the 20 cells above. That model gets its own preregistration before the ten are read. The scorer does not open them.

## Run

Tier G: 30 cells, seed 61, shuffled, on one vLLM server with the settings of tiers C, E and F (Qwen3-32B-FP8, vLLM 0.11.1, one B200, `max_num_seqs=2048`). Each cell has 30 s of warm-up, drains, and then measures 240 s of arrivals. About 2 h 40 min.

`python3 -m b200.f1_clean_sweep --tier G --gpu-index 0 --port 8000 --max-seqs 2048 --allocation <id> --out <dir>`

The run is INVALID if the manifest is not `COMPLETE`, a cell is invalid, prompts shared a cached prefix, or another process used the GPU during the run.

**Changed on 23 December, before any cell was run:** a tier G cell needs at least 100 requests, not 200. (2048, 512) at 0.64 requests per second gets 160 arrivals in 240 s, so the old minimum would have stopped the run there. Shapes, rates, seed, predictions and pass mark are unchanged. The p95 of 160 requests is noisier than the others. Also, a request planned inside the 240 s still counts when the client sends it up to 0.5 s late. Before, one request sent 11 ms late could have ended the whole run. Arrival times are unchanged.

## Predictions (MODELED, TTFT p95 in seconds, for a startup KV cache of 443,536 tokens)

| Shape | 0.2 | 0.4 | 0.6 | 0.8 | 0.9 |
|---|---:|---:|---:|---:|---:|
| (256, 64) | 0.98 | 1.39 | 3.95 | 5.43 | 6.14 |
| (256, 512) | 1.61 | 2.79 | 6.33 | 7.52 | 8.41 |
| (2048, 64) | 1.13 | 1.67 | 3.38 | 6.01 | 10.13 |
| (2048, 512) | 1.73 | 2.66 | 4.46 | 6.77 | 9.32 |

## Limits, stated before the data

- Poisson arrivals with one shape at a time are still simpler than real traffic, which comes in bursts and mixes shapes.
- The historical sweep ran with a different `max_num_seqs` (512) and the server's default batch limit. Part of any error could come from that.
- At 0.2 the conversion gives fewer than the 16 requests in flight that the historical sweep started at, so F1 extrapolates there.
- Each cell starts from an empty server, so its first seconds are easier than steady state.
