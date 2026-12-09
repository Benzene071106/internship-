# Cross-platform handoff validation

Tested integration head `920385e8bb33c276e65c30ac70f79a0ca4429bef`. It combines the non-frozen Friday handoff, the approval-variable runbook, and the seven Phase 1 edge cases. It leaves the queue candidate and frozen paths separate.

| Environment | Command | Raw pytest tail |
|---|---|---|
| Windows | `python -m pytest -q -ra` | `217 passed, 2 skipped in 14.39s` |
| Kali WSL2, Linux 5.15 x86_64 | `python3 -m pytest -q -ra` | `217 passed, 2 skipped in 37.57s` |

Both runs skipped the native `promtool` and `amtool` checks because neither executable was available. The Linux run used the repository's existing dependencies as isolated Linux wheels loaded through PYTHONPATH. This adds cross-platform evidence for G14. G13 native validation, the idle-gated DGX dry run, and live benchmark evidence remain open. The scheduled evidence audits retain their original times.
