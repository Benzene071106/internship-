# DGX fairness runbook

Use this on the DGX only from a reviewed checkout, with the existing vLLM environment active. Reserve a quiet GPU slot and confirm the normal serving port is free.

```sh
source ~/venvs/ops/bin/activate
cd ~/run-<reviewed-hash>
bash scripts/dgx_fairness.sh
```

The script samples the selected GPU three times, five seconds apart, and refuses to start if any sample is above 4096 MiB or at least 30% utilization. It starts Qwen3-32B-FP8 through the existing [B200 launcher](../../b200/full_sweep.sh), whose measured-run startup still waits for at most 2048 MiB. No override is needed.

The two gateway arms use floods of 100 and 150 with 256 prompt words and up to 128 output tokens. Each writes separately under the printed run directory in `~/sweeps`. The script stops its own server before sampling the GPU again, then writes `manifest.json` and a sibling ZIP. Any sampled utilization above 10% gives the archive the `B200 (DGX) shared-GPU` label. Those samples bracket the workload. They cannot establish that the GPU stayed idle throughout it.

Check the manifest status and the two `results.md` files before using the archive as evidence. Inspect `launcher.log` if startup fails. This procedure does not itself supply a B200 result.
