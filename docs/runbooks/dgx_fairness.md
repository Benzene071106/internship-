# DGX fairness runbook

Use this on the DGX only from a reviewed checkout, with the existing vLLM environment active. Reserve a quiet GPU slot and confirm the normal serving port is free.

```sh
source ~/venvs/ops/bin/activate
cd ~/run-<reviewed-hash>
bash scripts/dgx_fairness.sh
```

The script samples the selected GPU three times, five seconds apart, and refuses to start if any sample is above 2048 MiB or at least 30% utilization. The memory limit matches the [B200 launcher](../../b200/full_sweep.sh), which waits for at most 2048 MiB before starting Qwen3-32B-FP8. An earlier outer limit of 4096 MiB let a 3132 MiB reading pass the first check and then time out in the launcher on 17 Dec 2026. No override is needed or allowed.

vLLM is installed in `~/venvs/ops`, so run `source ~/venvs/ops/bin/activate` first. The launcher now refuses before any GPU sample if `vllm` is not on PATH. On 17 Dec 2026 two launches without the venv passed the GPU gate and then failed with `setsid: failed to execute vllm`. By default the gateway arms use floods of 100 and 150 with 256 prompt words and up to 128 output tokens. `FLOODS="100 150 300"` chooses other floods. `DISTINCT_PROMPTS=1` starts each prompt with a unique random id so requests share no cached prefix. The manifest records both settings. Example: `FLOODS="100 150 300" DISTINCT_PROMPTS=1 bash scripts/dgx_fairness.sh`. Each writes separately under the printed run directory in `~/sweeps`. The script stops its own server before sampling the GPU again, then writes `manifest.json` and a sibling ZIP. Any sampled utilization above 10% gives the archive the `B200 (DGX) shared-GPU` label. Those samples bracket the workload. They cannot establish that the GPU stayed idle throughout it.

Check the manifest status and the two `results.md` files before using the archive as evidence. Inspect `launcher.log` if startup fails. This procedure does not itself supply a B200 result.
