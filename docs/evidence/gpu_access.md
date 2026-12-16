# Shared B200 access, 14–16 Dec 2026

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
| 2026-12-16 05:46:12 | GPU free (936 MiB, 0%); gate passed; dry run of the queue started on commit 1ba7595 |
| 2026-12-16 06:10:52 | Dry run ended "not clean": the results publisher could not push (the DGX holds no Git credentials). The real run was not started |
| 2026-12-16 07:17–07:25 | Watcher relaunched with publishing disabled; GPU gate refused at 47397, 42391, 40279, 37048 and 28704 MiB in use (98–100% utilisation). Watcher exited when `main` moved |

Our only process touching the GPU devices was a read-only `nvidia-smi` monitoring loop; the leftover `vllm` entries were defunct zombies holding no memory. The memory in use belonged to a process outside our container, which `nvidia-smi` in our container could not list.

**The 16 Dec dry run is a plumbing check, not a measurement.** Its arms were 30 s long. Its gateway controls did not meet their own expectations (A/A and delay controls INCONCLUSIVE), so none of its numbers are used as results.

**Decision.** On 16 Dec the team decided to submit without the measured B200 run rather than keep waiting on a shared, busy GPU. Every B200 serving-latency and throughput figure in `docs/RESULTS.md` comes from the earlier sweep `13158109`. The only later B200 data is the host telemetry in [real_telemetry.md](real_telemetry.md).
