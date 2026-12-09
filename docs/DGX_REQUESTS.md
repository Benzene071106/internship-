# DGX requests for Harshit

Run only after reviewing the candidate commit and confirming the queue dry run can use the assigned B200. Benchmarks and GPU changes require a human operator.

1. G2/G3/G9/G10 smoke. From the reviewed checkout, activate the existing ops venv and run `DRY_RUN=1 python -m b200.night_queue --plan`. Check order and elapsed estimate. Then run `DRY_RUN=1 python -m b200.night_queue` if the plan and checkout are correct. The plan totals 9m 47s of windows, plus startup, extra crosscheck work if needed, and drains. Retain the queue log and manifest, including per-job reasons.
2. G4/G5/G8/G9/G10 evidence. After smoke and review, run `python -m b200.night_queue --plan` and then `python -m b200.night_queue`. Controls alone budget 30 minutes of windows. The plan estimates the remaining workload; actual runtime depends on startup, drain and fallback crosscheck. Retain per-arm summaries and raw request counts.
3. G13/G14 verification. On the reviewed Linux checkout run `python -m pytest -q`. If available, run `promtool check rules monitoring/rules/slo_burn.C60.yml`. Record the tool version and output. Run Alertmanager configuration validation when the notification and inhibition changes are ready.

## Questions for the lab administrator, 2026-12-09

- Is the assigned B200 shared concurrently? Which process or tenant attribution is visible from the container?
- Can the project reserve an exclusive B200 slot for clean repeats and acceptance?
- May measurement jobs run overnight? Are reservations or additional approvals required?
- Can the container restart during an overnight run? What restarts are scheduled, and which data paths and processes survive?

Use the reviewed DGX runbook. Preserve the same-window neighbour-load evidence for G16 along with results. Repeat shape 2048:64 at concurrency 256 and 384 during a clean slot to revisit the published fit exclusions.
