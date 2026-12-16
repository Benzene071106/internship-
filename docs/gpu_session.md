# GPU session for Monday, 14 December 2026 (IST)

Use the script from the reviewed runbook commit. Set `REVIEW_HASH` once from Harshit's explicit queue-ready message. Prep fetches the canonical origin and refuses if that commit is no longer main. The short directory and tmux names below use the first seven characters. Keep the shared checkout out of the run.

## Install and inspect

From a laptop-approved copy or a local Git object that already contains this script:

```bash
RUNBOOK_HASH='PASTE_REVIEWED_RUNBOOK_HASH'
mkdir -p ~/runs
git -C ~/internship- remote get-url origin
git -C ~/internship- show "$RUNBOOK_HASH:scripts/gpu_session.sh" > ~/runs/gpu_session.sh
cd ~/runs
REVIEW_HASH='PASTE_QUEUE_READY_HASH'
bash gpu_session.sh status
bash gpu_session.sh prep "$REVIEW_HASH"
```

Set `RUNBOOK_HASH` to the reviewed script commit before the `git show` line. Origin must point to `github.com/Benzene071106/internship-`. Check that no existing job owns the GPU, that prep prints both plans, and that the detached worktree is at the approved commit. The launcher expects the Ops venv at `~/venvs/ops` and the model to already be cached under `~/hf/hub`. Existing Git credentials can be used by the queue's normal results publisher. The runbook never prompts for Git credentials. Use `OPS_PUBLISH=0` if publishing has been disabled for this session.

## Run in order

| Step | Operator command from `~/runs` | Time excluding startup and drains | Check before moving on |
|---|---|---|---|
| Dry | `bash gpu_session.sh dry "$REVIEW_HASH"` | About 20 min | Check `status`, the same-hash console and the manifest. Dry comparison verdicts are diagnostic. |
| Real | `bash gpu_session.sh real "$REVIEW_HASH"` | About 4 h 26 min | Wait until the tmux session exits and the queue finishes. Read the final STATUS and per-job verdicts. |
| F1 Tier A | `bash gpu_session.sh f1 "$REVIEW_HASH"` | About 2 h 15 min | Confirm the exclusive allocation and the reviewed sequence limit first. Check the Tier A manifest and complete the integrity review before scoring. |
| Queue report | `bash gpu_session.sh report ~/sweeps/night-${REVIEW_HASH:0:7}` | A few seconds, depending on the folder | Read the Markdown report and charts in `~/runs/reports`. |

Both queue launches require three GPU readings five seconds apart with memory at most 4,096 MiB and utilization below 30% (loosened from 10% by the project owner on 16 Dec 2026; memory stays at 4,096 MiB, which already excludes a resident model). The readings are the only neighbour check, so any run launched above 10% is labelled shared-GPU. The real queue additionally enforces its existing 2,048 MiB server startup limit. A passing launch check covers the observed samples. Continuous neighbour-load evidence is needed for benchmark claims.

Real and F1 require the matching dry run to have ended with a terminal manifest and a recorded exit. A dry run can finish with comparison failures. Tracebacks, missing dependencies, port errors, and server startup failures block the next launch. Look at the console in `~/runs/dry-<short-hash>.log`, the queue logs, and `~/runs/DGX_LOG.md`.

F1 also requires memory at most 954 MiB and utilization below 5% for three samples. Set `F1_ALLOCATION` to the approved clean-slot evidence identifier and `F1_MAX_SEQS` to the approved sequence limit before running it. The collector checks the grid against the actual startup KV capacity. Tier A acquisition is separate from scoring. [F1 confirmation protocol](f1_clean_confirmation_protocol.md)

## Functional mode

Run `bash gpu_session.sh functional "$REVIEW_HASH"` for correctness checks on a shared B200. Prepare the reviewed hash first. Functional launches do not require a completed dry run. They run exclusively with respect to the dry, real, F1 and other functional sessions managed by this runbook.

Three samples, five seconds apart, must each have enough free device memory (total minus used). vLLM checks the same threshold again before it starts. The gate ignores utilization. A startup memory error ends the attempt with the server log as evidence. `FORCE=1`, `DRY_RUN=1` and any set `DRY_GPU_MEMORY_LIMIT_MIB` are refused for functional runs.

| Setting | Default | Accepted values |
|---|---|---|
| `FUNC_MIN_FREE_MIB` | 90000 | Integer 60000 through 140000 MiB |
| `FUNC_GPU_UTIL` | 0.45 | Decimal 0.30 through 0.55, inclusive |
| `FUNC_MAX_MINUTES` | 90 | Integer 1 through 120 minutes, including shutdown |
| `FUNC_BURSTGPT_DATA` | `data/BurstGPT_1.csv` in the reviewed worktree | Path to the verified BurstGPT CSV. Use an absolute path for data kept outside the worktree. |
| `FUNCTIONAL` | Set to 1 by the launcher | Internal queue and server mode switch |
| `OPS_PUBLISH` | Forced to 0 | Publication disabled in this mode |

Launches close at **17:00 Asia/Kolkata**. The earlier of the configured time box and **17:30 Asia/Kolkata** is the shutdown deadline. The queue reserves time to stop the gateway and vLLM before that deadline, then the launcher records `SESSION_EXIT`.

The Ops environment must already contain DuckDB and the normal gateway and vLLM dependencies. On the functional site, Prometheus on port 9090 must scrape the gateway at `127.0.0.1:8001` and forward the Watchdog rule to Alertmanager on port 9093. These checks read the existing monitoring services. The queue checks a streamed completion, gateway trace propagation and group admission, a verified FIT BurstGPT window compressed 2? at no more than four replay admissions per second, DuckDB row and trace reconciliation with a Parquet round trip, and the Prometheus-to-Alertmanager path.

Each launch uses a new `~/sweeps/functional-<hash>-<UTC stamp>/` and a matching console log under `~/runs`. Read `FUNCTIONAL_REPORT.md` for one PASS/FAIL per check with an evidence path. Functional manifests, status and summaries mark `mode: functional` and `measurements_valid: false`. Never use those artifacts for benchmark results, fits or performance reports.

## Optional live capture

While the gateway is serving on port 8001, run `bash gpu_session.sh live "$REVIEW_HASH" --frames 12` from a second terminal in `~/runs`. It polls gateway and vLLM metrics locally at the default 10-second window. The script prints the JSONL path and stops its collector if the gateway disappears. Use `status` to inspect default and runbook tmux sessions without changing the run. The runbook uses the socket at ~/runs/gpu-session.tmux.

The launcher keeps one attempt per mode and reviewed hash. If a session is interrupted, preserve its output and inspect the manifest and logs before arranging a reviewed recovery. The script leaves earlier artifacts in place.
