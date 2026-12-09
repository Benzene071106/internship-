# Ops Pre-flight handoff

Prepared for review on 9 December 2026. Harshit's 13:05 IST update reported no queue launch and no new benchmark data. The latest reviewed launch reference remains `c999da3ad8e2a8ec4796f8d2e614f8f3969f7696`. All code after it is on review branches. The queue freeze is still in force.

## Completed implementation and review order

Review the staged work in dependency order. Independent branches can be reviewed in parallel. The integrated status and handoff branches are convenient combined review heads. This handoff grants no merge permission.

| Review branch | Head | Dependency and state |
|---|---|---|
| `codex/dgx-runbook` | `8eb9c93` | C1. Nine Bash blocks parsed successfully and eight idle-gate cases passed with mock GPU output. Follow this runbook for the pinned launch. |
| `codex/shared-gpu-evidence` | `36ed9dc` | C2, based on the first runbook revision. Operator status, fit exclusions, G16, and administrator questions. The combined handoff includes the newer runbook. |
| `codex/shared-gpu-guard` | `fec54ea` | C3 optional and frozen. Reviewed separately. Requires Harshit approval and a newly reviewed launch commit. |
| `codex/twinloop-mechanism` | `2fe94e7` | T5. First branch in the twinloop stack. |
| `codex/twinloop-audit` | `39e84ee` | T6 on T5. |
| `codex/twinloop-drift` | `5eef457` | T7 on T6. |
| `codex/twinloop-openloop` | `7f6d6df` | T8 on T7. Synthetic M/D/1 verification only. |
| `codex/twinloop-recalibration` | `af0a881` | T9 on T8. Human-approved proposals and shadow checks with fakes. |
| `codex/detection-scoring` | `f898850` | T10. Reads receiver-timestamped Alertmanager captures. |
| `codex/monitoring-reliability` | `160e2a6` | T11, independent. Telegram is opt-in through a token file. |
| `codex/chaos-stage9` | `d213adb` | T14 on T10. Mocks only, human-approved execution required. |
| `codex/goodput` | `4fd9505` | T15, independent. The current SLO config yields an explicit missing-target result. |
| `codex/benchmark-evidence` | `ba91660` | T16, frozen branch only. Captures prefix and environment evidence in loadtest results. |
| `codex/pipeline-status` | `77bbb1b` | T12. Combines the non-frozen code and first C1/C2 documentation. |
| `codex/friday-handoff` | See this document's commit | T13. Adds the final laptop test summary, updated runbook and handoff. Leaves C3/T16 separate. |

The earlier queue, controls, replay timing, ASCII and benchmark-reporting changes are already incorporated in `c999da3`. The merged benchmark baseline reported `137 passed, 1 skipped in 14.93s` on Windows. A final Windows `python -m pytest -q` on this non-frozen review stack reported `210 passed, 2 skipped in 12.94s`. Native amtool and promtool were unavailable. No repository lint configuration was found. T11 fallback checked the YAML contract and Bash syntax.

## Open evidence and operating risks

- Get the lab administrator's answers on concurrent sharing, exclusive slots, overnight permission and restart behavior. A pre-launch snapshot does not establish clean measurements. G16 needs evidence of no neighbour load throughout each measurement.
- Keep 2048:64 at concurrency 256 and 384 out of F1 fits until clean repeats confirm. The original shared-GPU points remain useful for diagnostics. Person B owns application of the filter in the fit pipeline.
- No live gateway controls, crosscheck, repeat instability, open-loop accuracy, goodput, prefix-cache/environment completeness, or Stage 9 metrics have been verified from the current queue. Do not change gates after seeing results. Reject or flag incomplete evidence as specified in the audit.
- F1/F2 integration and audited live verdicts are pending. F3 and F4 v2 implementations and their owner integrations are not part of the combined branch. The simulator uses supplied models and synthetic tests. Held-out validation, leave-one-shape-out evidence, and the numbered System Pipeline diagram still need owner-supplied inputs.
- Install or use native amtool/promtool on the reviewed Linux checkout to validate notification routes and rules. Live Watchdog capture and Telegram delivery are unverified. Incident webhook collection remains a dependency for live scoring.

## DGX next actions for Harshit

Follow [DGX_RUNBOOK.md](DGX_RUNBOOK.md) for short pasteable commands. It checks the upstream and credential cache, creates or verifies the detached worktree derived from Harshit's `queue-ready <hash>` message, runs the 3-sample idle gate, and shows dry/real launch and resume commands. No one else runs these commands from this handoff. Inside the verified detached worktree after activating the ops venv:

```bash
cd "$work"
python -m pytest -q
DRY_RUN=1 python -m b200.night_queue --plan
```

Then follow the runbook's conditional dry launch. Inspect required job and control statuses. Run the real queue only after a clean idle check and approved slot, and retain the manifest and logs. Record same-window neighbour activity or exclusive-slot evidence. Retain raw requests and per-arm summaries for crosscheck, repeats and controls. Repeat 2048:64 at 256 and 384 in a clean slot before reconsidering the exclusions. Native rules/config validation needs the actual reviewed config and tool version. See [DGX_REQUESTS.md](DGX_REQUESTS.md) and [BENCHMARK_AUDIT.md](BENCHMARK_AUDIT.md).
