# Repository hygiene scan

Snapshot at the start of this review. The scan read tracked and non-generated untracked source files, plus blobs reachable from the laptop's Git refs. It checked for token and key shapes, private-key headers, credential assignments, Authorization literals, and credential-bearing URLs, including Grafana Cloud-style endpoints. Matches below contain locations and categories only.

## Credential-shaped matches

| Scope | File and line | Pattern |
|---|---|---|
| reachable history | `tests/test_publish_results.py:70` | credential assignment |
| reachable history | `tests/test_publish_results.py:74` | credential assignment |
| reachable history | `tests/test_publish_results.py:75` | credential in URL |
| reachable history | `tests/test_publish_results.py:78` | credential assignment |
| reachable history | `tests/test_publish_results.py:79` | credential in URL |
| reachable history | `tests/test_publish_results.py:83` | credential in URL |
| reachable history | `tests/test_publish_results.py:90` | credential assignment |
| reachable history | `tests/test_publish_results.py:95` | credential in URL |
| reachable history | `tests/test_run_evidence.py:44` | credential assignment |
| reachable history | `tests/test_run_evidence.py:46` | credential assignment |
| working tree | `tests/test_publish_results.py:74` | credential assignment |
| working tree | `tests/test_publish_results.py:79` | credential in URL |

All returned locations are in test files. A pattern scan cannot establish credential validity or rule out other secrets. Generated laptop artifacts, ignored personal files, unreachable Git objects, external repositories, and remote refs absent locally were outside this scan.

## Size, licensing and links

- The tracked tree and reachable Git blobs had no files over the requested size cutoff. Generated laptop artifacts are outside the repository inventory.
- The project is licensed under MIT ([LICENSE](../../LICENSE)), decided by the owner on 17 Dec 2026. The vendored dashboard keeps its own license. [Vendored license](../../monitoring/demo/LICENSE-vLLM)
- The root ignore rules now exclude the generated `out/` directory. [Ignore rules](../../.gitignore)
- The README relative file-link scan found no missing files. External destinations and anchors were outside this check. [README](../../README.md)

## Branch and pull request snapshot

The GitHub open-pull API returned no open PRs at the start of the scan. Review branches created for this handoff may appear in the live list. [Open PRs](https://github.com/Benzene071106/internship-/pulls)

The local remote-tracking refs below were not ancestors of the scanned main revision. A squash-merged branch can appear here even when its changes are already on main. Branch cleanup needs a person to check ownership and retention. [GitHub branches](https://github.com/Benzene071106/internship-/branches)

<details>
<summary>Remote-tracking branches outside main ancestry</summary>

```text
origin/archive/onedrive-diagnose
origin/claude/gateway-port-fix
origin/claude/t4-backtest
origin/codex/adversarial-validation
origin/codex/benchmark-audit-2
origin/codex/benchmark-audit-3
origin/codex/benchmark-evidence
origin/codex/burstgpt-burn-rule-tests
origin/codex/chaos-stage9
origin/codex/ci-hardening
origin/codex/claims-audit
origin/codex/consistency-audit
origin/codex/controls-warmup
origin/codex/crosscheck-detail
origin/codex/crosscheck-diagnosis
origin/codex/demo-script
origin/codex/demo-traffic
origin/codex/detection-scoring
origin/codex/dgx-prom-example
origin/codex/dgx-runbook
origin/codex/evidence-index
origin/codex/f1-generalization
origin/codex/f1-nested-candidate
origin/codex/f1-nested-frozen-752b904
origin/codex/f1-sweep-gate
origin/codex/f3-known-answer
origin/codex/friday-handoff
origin/codex/gc-metrics-export
origin/codex/goodput
origin/codex/grafana-export-runbook
origin/codex/idle-watch-analysis
origin/codex/linux-handoff-validation
origin/codex/merge-rehearsal
origin/codex/monitoring-reliability
origin/codex/monitoring-stress-validation
origin/codex/parquet-recorder
origin/codex/pipeline-status
origin/codex/pipeline-status-reconcile
origin/codex/post-run-pipeline
origin/codex/proposal-draft
origin/codex/proposal-evidence-index
origin/codex/publish-after-run
origin/codex/queue-candidate-burstgpt
origin/codex/queue-failure-evidence
origin/codex/queue-ready-candidate
origin/codex/queue-runbook-variable
origin/codex/readme-quickstart
origin/codex/replay-interruption-recovery
origin/codex/shared-gpu-evidence
origin/codex/shared-gpu-guard
origin/codex/slides-outline
origin/codex/spoken-5min
origin/codex/stage1-supplementary
origin/codex/t4-backtest-tests
origin/codex/t4-refit
origin/codex/telemetry-burn-rule-validation
origin/codex/telemetry-incident-integration
origin/codex/twinloop-drift
origin/codex/twinloop-edge-cases
origin/codex/twinloop-openloop
origin/codex/twinloop-recalibration
origin/codex/watchdog-capture-hardening
origin/demo/f2-gate-blocks-risky
origin/results
origin/task8-results-push
origin/task9-monitoring
```

</details>

## Decisions needed

- Resolved 17 Dec 2026: project license is MIT. The vendored dashboard license still covers the vendored dashboard.
- Review the redacted test-fixture matches before deciding whether any credential investigation is needed.
- Confirm branch retention with the owners. This scan did not delete branches or rewrite history.
