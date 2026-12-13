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

Both queue launches require three GPU readings five seconds apart with memory at most 4,096 MiB and utilization below 10%. The real queue additionally enforces its existing 2,048 MiB server startup limit. A passing launch check covers the observed samples. Continuous neighbour-load evidence is needed for benchmark claims.

Real and F1 require the matching dry run to have ended with a terminal manifest and a recorded exit. A dry run can finish with comparison failures. Tracebacks, missing dependencies, port errors, and server startup failures block the next launch. Look at the console in `~/runs/dry-<short-hash>.log`, the queue logs, and `~/runs/DGX_LOG.md`.

F1 also requires memory at most 954 MiB and utilization below 5% for three samples. Set `F1_ALLOCATION` to the approved clean-slot evidence identifier and `F1_MAX_SEQS` to the approved sequence limit before running it. The collector checks the grid against the actual startup KV capacity. Tier A acquisition is separate from scoring. [F1 confirmation protocol](f1_clean_confirmation_protocol.md)

## Optional live capture

While the gateway is serving on port 8001, run `bash gpu_session.sh live "$REVIEW_HASH" --frames 12` from a second terminal in `~/runs`. It polls gateway and vLLM metrics locally at the default 10-second window. The script prints the JSONL path and stops its collector if the gateway disappears. Use `status` to inspect default and runbook tmux sessions without changing the run. The runbook uses the socket at ~/runs/gpu-session.tmux.

The launcher keeps one attempt per mode and reviewed hash. If a session is interrupted, preserve its output and inspect the manifest and logs before arranging a reviewed recovery. The script leaves earlier artifacts in place.
