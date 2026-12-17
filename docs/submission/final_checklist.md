# Final submission checklist

## Before feature freeze (Thu 17 Dec)

- [x] Merge the evidence consistency audit and reproduction guide. [Audit](../reviews/consistency-audit.md) · [Reproduction commands](reproduce.md)
- [x] Merge the T4 sweep, refit and breach backtest evidence. [Sweep](../evidence/t4_sweep/README.md) · [Refit](../evidence/t4_validation.md) · [Backtest](../evidence/t4_backtest.md)
- [x] Merge the Grafana Cloud export runbook and the repository hygiene audit. [Runbook](../evidence/grafana_export_runbook.md) · [Hygiene audit](../reviews/repo-hygiene.md)
- [x] Merge the real-engine T4 fairness evidence, the KV-capped T4 sweep evidence, the DGX fairness launcher and the submission alignment. [Fairness](../evidence/t4_fairness.md) · [KV-capped sweep](../evidence/t4_kvpressure/README.md) · [Launcher runbook](../runbooks/dgx_fairness.md)
- [x] Clean-clone smoke test of `main` (README install, full tests, compose config, quickstart demo). [Record](../reviews/clean-clone-main.md)
- [ ] Keep remaining changes scoped to documentation, tests, and verified fixes.
- [ ] On the reviewed submission head, run `python scripts/check_results_numbers.py` and `python -m pytest -q tests`. Retain raw output with each review.
- [x] Verify the evidence labels and cross-links in the submission and reviewer material. [Results](../RESULTS.md) · [Evidence index](../evidence/INDEX.md) · [Reproduction commands](reproduce.md)
- [x] Rehearse the demonstration with the CPU mock and keep the historical accelerator evidence distinct. [Walkthrough](../demo_script.md)

## Before submission

Submission deadline: Friday, 18 December 2026, 8:00 a.m.

- [x] Record the confirmed submission deadline.
- [ ] **Harshit only** · Run the Grafana Cloud export privately and review the offline evaluation. [Export runbook](../evidence/grafana_export_runbook.md)
- [x] Project LICENSE decided: MIT ([LICENSE](../../LICENSE)). [Hygiene audit](../reviews/repo-hygiene.md#decisions-needed)
- [x] DGX fairness run done on 17 Dec 2026 (gate passed, three readings of 936 MiB and 0% before and after, label B200 (DGX)). [DGX fairness evidence](../evidence/dgx_fairness.md)
- [ ] **Harshit only** · Delete the Grafana Cloud read token used for the offline export.
- [x] Review the final proposal, spoken version, and presentation against the evidence. [Proposal](proposal.md) · [Spoken version](spoken_5min.md) · [Presentation outline](slides_outline.md)
- [x] Record the release commit and test output. [Release record](../reviews/release-record.md)
- [ ] Verify that all draft changes needed for delivery have explicit owner approval. Record outstanding limitations in the submission.

## Not measured (state these plainly in the submission)

- Fairness on the B200 beyond one session: one launch, floods 100 and 150 only, no flood 300, identical prompts (high prefix-cache hit rate), nothing measured during the run itself. A second launch on 17 Dec was refused by the GPU gate. [DGX fairness evidence](../evidence/dgx_fairness.md) · [T4 fairness](../evidence/t4_fairness.md)
- Predictive-alert lead time on real data. The Grafana replay was INCONCLUSIVE (no firings). The T4 KV-cap scrape fired and was confirmed once (90 s lead, 0 false alarms, 1 unknown), which shows the rule runs on a real vLLM metric but is not a rate. [Grafana replay](../evidence/predictive_real.md) · [T4 KV scrape](../evidence/t4_kv_scrape.md)
- vLLM metrics on the DGX. Prometheus scrapes only host and GPU exporters there.
- Tenant identity is an unauthenticated header. [Known limits](../known_limits.md) · [Hardening roadmap](../roadmap_hardening.md)
- The twin beyond the KV cap: median TTFT p95 error was 97.85% on the T4 KV-capped sweep (FAIL) versus 7.60% unsaturated, so F2 treats concurrency above KV capacity as RISKY rather than trusting the estimate. [T4 validation](../evidence/t4_kvpressure/README.md)

## Owners

- **A · Harshit** — confirms the deadline and final go/no-go, and coordinates any DGX activity and faculty handoff.
- **B · Ranveer** — reviews twin claims, evidence boundaries, and the candidate model status.
- **Codex** — prepares review branches, runs laptop checks, and records evidence gaps for review.

## Go/No-go items

- **Go** once evidence links resolve, the checker and tests are recorded, and each result retains its MEASURED, SYNTHETIC or MODELED label. [Evidence index](../evidence/INDEX.md)
- **Hold** a claim if its artifact, environment label, or original source cannot be confirmed. Keep the serving-run status and candidate-model limitations as documented. [Submission limits](../RESULTS.md#limits)
- License resolved (MIT). Hold external distribution only if the publication scope is unresolved. [Hygiene decisions](../reviews/repo-hygiene.md#decisions-needed)
