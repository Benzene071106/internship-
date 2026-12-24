# J4, another model: preregistration

Written and committed before the run. Predictions are MODELED, collected values will be MEASURED. The run is scored once. Nothing changes after a value is read.

## The question

Everything we claim holds for one model, Qwen3-32B-FP8. Does the simulator work for a model with another architecture if we first spend about 10 minutes measuring how long its GPU steps take?

**The model is `Qwen/Qwen3-30B-A3B-FP8`**, a mixture of experts (`Qwen3MoeForCausalLM`), chosen by Tiwari on 23 December 2026, before the run. By its configuration a token needs 98,304 bytes of KV cache, so about 1.2 million tokens should fit. The rule for choosing it was: it must have another architecture, for example a mixture of experts or another family, and its weights must already be on the DGX. The launcher refuses `Qwen3ForCausalLM` and never downloads.

## The run

One server, vLLM 0.11.1, one B200, `max_num_seqs=2048`, about 80 minutes.

1. **Calibration.** Single prompts of 1024, 2048, 3072 and 4080 tokens and each plus one, 10 times. Then 1 to 256 requests that only generate, twice. This gives six constants: the base and per-token cost of reading, the extra cost when the token count is not a multiple of 4, and the three costs of generating.
2. **Predictions.** The script writes them to `predictions.json` before the first test cell. Nobody can adjust them.
3. **Test.** 12 cells of 240 s: 1024:256, 2048:128, 1536:512 and 2048:640, each at 0.5, 1.0 and 1.5 times the KV cache, in shuffled order (seed 73). The number of clients follows from the cache size that vLLM prints.

What calibration cannot see is scaled from Qwen3-32B: the costs of reading beside generating requests follow the per-token cost, and the slow steps above 6,600 tokens follow the multiple-of-4 cost. The time to take a request in stays the same. These are assumptions, and a miss may come from them.

## Verdict

| Verdict | Rule |
|---|---|
| PASS | the median TTFT p95 error over the 12 cells is at most 15% |
| FAIL | it is higher |
| INVALID | a request fails, or another process comes or goes on the GPU |

Also reported, not part of the verdict: the error with the constants of Qwen3-32B, to show what calibration is worth.

The run stops without a score if the KV cache is below 330,000 tokens, because the calibration would not fit, or above about 1.7 million, because a cell would need more than 2,048 clients.

I expect a median error between 8% and 20%, so this can go either way.

## Commands for the DGX

After J7, the alignment probe and J8. First see which models are there, and which architecture they have:

```bash
grep -A1 '"architectures"' ~/hf/hub/models--*/snapshots/*/config.json
```

Then, with the name of the model:

```bash
git clone -q https://github.com/Benzene071106/internship- ~/model-run && cd ~/model-run
source ~/venvs/ops/bin/activate
MODEL=Qwen/Qwen3-30B-A3B-FP8 nohup setsid bash scripts/run_probe.sh model > ~/model_run.log 2>&1 < /dev/null &
tail -f ~/model_run.log
```

Keep the whole `~/sweeps/model-*` folder. A stopped run has no score.

The rehearsal used a fake vLLM with invented, faster step times. The calibration found the constants it can see to within about 25%, apart from the split between the three costs of generating. The fake server has no memory limit, so it cannot rehearse the overload cells properly.
