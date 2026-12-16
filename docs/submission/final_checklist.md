# Final submission checklist

## Before feature freeze (Thu 17 Dec)

- [x] Merge the evidence consistency audit and reproduction guide. [Audit](../reviews/consistency-audit.md) · [Reproduction commands](reproduce.md)
- [x] Merge the T4 sweep, refit and breach backtest evidence. [Sweep](../evidence/t4_sweep/README.md) · [Refit](../evidence/t4_validation.md) · [Backtest](../evidence/t4_backtest.md)
- [x] Merge the Grafana Cloud export runbook and the repository hygiene audit. [Runbook](../evidence/grafana_export_runbook.md) · [Hygiene audit](../reviews/repo-hygiene.md)
- [ ] Keep remaining changes scoped to documentation, tests, and verified fixes.
- [ ] On the reviewed submission head, run `python scripts/check_results_numbers.py` and `python -m pytest -q tests`. Retain raw output with each review.
- [ ] Verify the evidence labels and cross-links in the submission and reviewer material. [Results](../RESULTS.md) · [Evidence index](../evidence/INDEX.md) · [Reproduction commands](reproduce.md)
- [ ] Rehearse the demonstration with the CPU mock and keep the historical accelerator evidence distinct. [Walkthrough](demo_script.md)

## Before submission

20 Dec 2026 is a Sunday. Harshit needs to confirm the actual submission deadline.

- [ ] **Harshit only** · Confirm the actual deadline, time, and timezone.
- [ ] **Harshit only** · Run the Grafana Cloud export privately and review the offline evaluation. [Export runbook](../evidence/grafana_export_runbook.md)
- [ ] **Harshit only** · Decide the project LICENSE and distribution scope. [Hygiene audit](../reviews/repo-hygiene.md#decisions-needed)
- [ ] Review the final proposal, spoken version, and presentation against the evidence. [Proposal](proposal.md) · [Spoken version](spoken_5min.md) · [Presentation outline](slides_outline.md)
- [ ] Record the release commit and test output. [Hygiene audit](../reviews/repo-hygiene.md)
- [ ] Verify that all draft changes needed for delivery have explicit owner approval. Record outstanding limitations in the submission.

## Owners

- **A · Harshit** — confirms the deadline and final go/no-go, and coordinates any DGX activity and faculty handoff.
- **B · Ranveer** — reviews twin claims, evidence boundaries, and the candidate model status.
- **Codex** — prepares review branches, runs laptop checks, and records evidence gaps for review.

## Go/No-go items

- **Go** once evidence links resolve, the checker and tests are recorded, and each result retains its MEASURED, SYNTHETIC or MODELED label. [Evidence index](../evidence/INDEX.md)
- **Hold** a claim if its artifact, environment label, or original source cannot be confirmed. Keep the serving-run status and candidate-model limitations as documented. [Submission limits](../RESULTS.md#limits)
- **Hold** external distribution if the license or publication scope is unresolved. [Hygiene decisions](../reviews/repo-hygiene.md#decisions-needed)
