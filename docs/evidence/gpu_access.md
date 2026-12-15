# Shared B200 access, 14–15 Dec 2026

The measured B200 serving run did not take place. This record lists what the DGX logs showed; times are UTC.

**Gate.** The run launcher (`scripts/gpu_session.sh`) starts only when the GPU shows at most 4096 MiB in use and under 10% utilisation for three consecutive samples, so that another user's load cannot contaminate the latency measurements. The gate was never weakened or bypassed.

**Watcher.** `go_real.sh` retried the dry run every 30 seconds and would have started the real run after a clean dry run.

| Time (UTC) | Observation (from `~/runs/go_real.log`, `~/runs/DGX_LOG.md`, `nvidia-smi`) |
|---|---|
| 2026-12-14 11:09:13 | Watcher started; first launch refused by the GPU gate at 14820 MiB in use |
| 2026-12-14 11:46:07 | Watcher re-pinned to the new main commit after a merge; refused at 14820 MiB |
| 2026-12-14 12:35:44 | 169 refusals so far; 14820 MiB in use; no session, run directory or GPU process of ours present |
| 2026-12-14 23:44:17 | Last refusal at 14820 MiB; watcher exited with "gate never opened for dry" |
| 2026-12-15 07:13:25 | 36282 MiB in use at 98% utilisation; nothing of ours running |
| 2026-12-15 07:52:32 | 47878 MiB in use; nothing of ours running |

Our only process touching the GPU devices was a read-only `nvidia-smi` monitoring loop; the leftover `vllm` entries were defunct zombies holding no memory. The memory in use belonged to a process outside our container, which `nvidia-smi` in our container could not list.

On 15 Dec the team decided to submit without the measured run rather than measure on a shared, busy GPU.
