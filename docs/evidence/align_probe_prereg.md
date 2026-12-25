# Alignment probe: preregistration

Written and committed before the run. Predictions are MODELED, collected values will be MEASURED. The run is scored once. Nothing changes after a value is read.

## The question

In the logs of 18 December, GPU steps whose token count was not a multiple of 4 took about three times as long, and about five times as long above 6,600 tokens. Example: 5,436 tokens took 0.25 s and 5,437 took 0.80 s. That pattern was found by looking back at busy runs. This probe tests it directly, on an idle server.

## The run

- One request at a time, one output token, so each request is one GPU step with exactly the prompt's tokens.
- Prompt lengths 1024, 2048, 3072 and 4080, each plus 0, 1, 2, 3 and 4. Twenty repeats of each, 400 requests in random order (seed 67), after 12 warm-up requests.
- Every prompt is random and has its own cache salt, so no prefix is reused.
- The server settings are those of the 18 December runs: Qwen3-32B-FP8, vLLM 0.11.1, one B200.
- `bash scripts/align_probe.sh`, about 5 minutes, mostly the start of vLLM. It refuses to start before J7 is COMPLETE, while another job of ours waits or runs, or while anyone uses the GPU.

*(25 December 2026: three starts ended without a result. The likely reason: a request asks for one token, and if that token has no visible text, our reader took it for an error. The time now counts from the arrival of the token, with or without text. Nobody has seen a measured value. Prompts, order and pass rule are unchanged. The prefix sweep and J4 read their single tokens in the same way. They start the alignment probe first if it has no result, and go on without it if it fails again.)*

## Commands for the DGX

Run it after J7 is COMPLETE and **before J8 is queued**, because the launcher refuses while J8 waits. *(Changed on 23 December, before either run: J8 goes first and the probe follows it. The two do not use each other's data.)*

```bash
git clone -q https://github.com/Benzene071106/internship- ~/align-run && cd ~/align-run
source ~/venvs/ops/bin/activate
bash scripts/align_probe.sh
```

It prints the verdict and the path of `align_probe.json`. Keep the whole `~/sweeps/align-*` folder. Ctrl-C stops it and its own vLLM; a stopped run has no score.

## Verdict

Slowdown is the median TTFT of a length divided by the mean of the medians of its two aligned neighbours (+0 and +4). There are 12 unaligned lengths.

| Verdict | Rule |
|---|---|
| CONFIRMED | all 12 slowdowns are at least 2.0 |
| REFUTED | all 12 are below 1.2 |
| MIXED | anything else |

The run is INVALID if a request fails or if a process comes or goes on the GPU.

## Predictions: TTFT in seconds

These are the simulator's step times. They leave out the few milliseconds of HTTP, so measured values should be slightly higher.

| Prompt tokens | +0 | +1 | +2 | +3 | +4 | Slowdown |
|---:|---:|---:|---:|---:|---:|---:|
| 1024 | 0.066 | 0.167 | 0.167 | 0.167 | 0.066 | 2.5x |
| 2048 | 0.112 | 0.314 | 0.314 | 0.314 | 0.112 | 2.8x |
| 3072 | 0.158 | 0.461 | 0.461 | 0.461 | 0.159 | 2.9x |
| 4080 | 0.204 | 0.606 | 0.606 | 0.606 | 0.204 | 3.0x |

I expect CONFIRMED.

## What it would and would not mean

- CONFIRMED means the simulator is right about these steps, and that a scheduler which keeps every step at a multiple of 4 could serve more traffic. The simulator puts the gain at 30% to 66% more requests per second within a 3 s target, for five workloads. **That gain is modeled and is not tested here.** It would need a change inside vLLM and a second test.
- REFUTED means the slow steps in the logs have another cause, and the simulator and F1 v2 are wrong wherever they rely on it.
- The probe cannot reach steps above 4,095 tokens, so the five-fold tier stays untested. It says nothing about why the steps are slow.
