# T10 detection scoring review

## Input contract

The repo currently routes alerts to `/alerts` via the placeholder in `monitoring/alertmanager.yml`. There is no incident receiver or persisted incident format in this checkout. The offline scorer reads the actual Alertmanager v4 webhook payload inside a proposed capture envelope. The receiver must supply `received_ts` in Unix wall-clock seconds and store the raw object under `payload`, one envelope per UTF-8 JSONL line. A bare webhook has no receiver timestamp and cannot establish detection latency. [Alertmanager webhook format](https://prometheus.io/docs/alerting/latest/configuration/#webhook_config)

Ground truth is UTF-8 CSV with `incident_id,type,group,start_ts,end_ts`, where `tenant` can replace `group`. Timestamps are Unix wall-clock seconds by default. Use trace-relative seconds only with `--trace-origin-wall`, the Unix timestamp corresponding to trace offset zero. In that mode the wall timestamp is `origin + offset/C`. All delay summaries report both wall seconds and trace-equivalent seconds.

```bash
python -m eval.score_detection --truth ground_truth.csv --alerts captures.jsonl --compression 60
```

## Scoring choices

- One alert episode per fingerprint and start timestamp, using the first firing receipt. Exclude Watchdog, probes and resolved-only episodes. Flag webhook truncation.
- Match episodes one-to-one by group and receipt time in the incident's half-open window. An explicit `incident_type` label must agree. Generic alerts are credited for detection only. Their unmatched episodes are reported separately from per-type false positives. For overlaps, maximize the number of matches and favor earlier receipts deterministically.
- MTTD is incident onset to the first matched firing receipt. MTTR is incident onset to a matched resolved notification at or after the ground-truth end, with an alert end timestamp also at or after the ground-truth end. Missing recoveries are counted separately. This measures observed alert resolution, which still requires live capture to verify.
- Alert compression is eligible firing deliveries divided by unique alert episodes. Incident-engine correlation and its compression remain unverified. Undefined ratios and empty timing summaries are null.

## Verification

Files: `eval/score_detection.py`, `tests/test_score_detection.py`, this review and the Codex log. G12/G14/G15 synthetic evidence only. The hand-scored fixture gives 2 TP, 1 FP, 1 FN, precision and recall 2/3, median MTTD 7 wall seconds and p90 10 wall seconds. Four firing deliveries compress to three alert episodes. These are fixture values, not measured targets.

The 12 synthetic cases each ran 20 times: `240 passed in 1.04s`. Full Windows suite: `149 passed, 1 skipped in 13.38s`. The skip is promtool. Linux, live capture, and injection-run scoring remain pending. No dependencies added.
