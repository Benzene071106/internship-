# Reproduce the submission results

Run from the repo root with the [reviewer Python environment](../../README.md#reviewer-demo) on PATH and full Git history. The shell commands below use a POSIX shell. Use a fresh `out/repro` directory. These commands either recompute existing results or exercise the implementation behind recorded measurements. Mock timings can vary across laptop runs. For the fairness run, a low process file-descriptor limit can interrupt the test. Raise the soft limit within the system's existing hard limit if needed.

```sh
mkdir -p out/repro
drill() { python scripts/drills.py --only "$1" --out "out/repro/drill-$1"; }
rules() { (cd monitoring/rules && promtool test rules predictive_test.yml availability_test.yml); }
fairness() { python scripts/fairness.py --out out/repro/fairness; }
```

Run the shared rule or fairness command once and compare the corresponding rows. Before running F4, follow the [recorded trace and analysis setup](../f4_v2_results.md). A clean clone contains neither the trace nor the analysis extra. The drill function takes the scenario name shown below and uses the installed Prometheus and Alertmanager on PATH. For a combined run use `python scripts/drills.py --out out/repro/drills`.

| Headline claim | Command | Expected output or record | Compare with | Rough runtime | External tools or hardware | Label |
|---|---|---|---|---|---|---|
| Fleet panels, rows, SLO and log queries | `python scripts/check_results_numbers.py` and `python -m pytest -q tests/test_fleet_dashboard.py` | Cited counts validate and Fleet fixtures pass | [Fleet JSON](../../monitoring/demo/dashboards/fleet.json) · [RESULTS](../RESULTS.md#unified-observability) | Seconds | None for fixture checks | SYNTHETIC |
| DGX host and NVML remote write, counter sample and shared-card load | Historical record only | Committed scrape and forwarding excerpts | [DGX telemetry](../evidence/real_telemetry.md) | Record review | Original data requires DGX and Cloud access | MEASURED |
| Console source labels | `python -m pytest -q tests/test_console.py` | Connected and missing-source fixture checks | [Console description](../console.md) | Seconds | None for fixture checks | SYNTHETIC |
| Gateway tracing and local OTLP export | `python -m pytest -q tests/test_gateway_tracing.py` | Span propagation and first-token checks. Original receiver output is recorded separately. | [OTLP record](../evidence/submission_checks.md) | Seconds | Tracing extra for fixtures. Docker for the Jaeger demo. | MEASURED on mock workload |
| NVML exporter, host exporter and mock gateway targets | `python -m pytest -q tests/test_fleet_dashboard.py` | Demo scrape configuration test. Dashboard activation is separate. | [Demo Prometheus config](../../monitoring/demo/prometheus.yml) · [DGX record](../evidence/real_telemetry.md) | Seconds | Docker for the full Compose UI. GPU for new physical readings. | SYNTHETIC fixture and MEASURED DGX record |
| Disk-fill warning | `rules` | SUCCESS for the predictive fixture file. The disk assertion and lead-time interpretation are in the rule evidence. | [Fixture](../../monitoring/rules/predictive_test.yml) · [Rule evidence](../proactive_ops.md) | Seconds | promtool | SYNTHETIC |
| Memory-exhaustion warning | `rules` | SUCCESS for the predictive fixtures. Inspect the memory assertion. | [Rule evidence](../proactive_ops.md) | Seconds | promtool | SYNTHETIC |
| KV-cache warning | `rules` | SUCCESS for the predictive fixtures. Inspect the KV assertion. | [Rule evidence](../proactive_ops.md) | Seconds | promtool | SYNTHETIC |
| Growing request queue | `rules` | SUCCESS for the predictive fixtures. Inspect the queue assertion. | [Rule evidence](../proactive_ops.md) | Seconds | promtool | SYNTHETIC |
| Deliberate pre-flight rejection | See risky proposal command below | RISKY with the upper TTFT printed. The deliberate rejection has a nonzero exit. | [Recorded verdict](../evidence/submission_checks.md) | Seconds after checkout | Full Git history | MODELED |
| Incident actions, escalation and postmortem | `python -m pytest -q tests/test_incident_lifecycle_actions.py` | Lifecycle fixture results | [Incident lifecycle](../incident_lifecycle.md) | Seconds | None | SYNTHETIC |
| Backend-down drill | `drill backend-down` | Backend-down row in `out/repro/drill-backend-down/results.md` | [Recorded drill timings](../evidence/drills.md) | Minutes | Prometheus and Alertmanager | MEASURED on mock workload |
| Upstream-errors drill | `drill errors` | Errors row in `out/repro/drill-errors/results.md` | [Recorded drill timings](../evidence/drills.md) | Minutes | Prometheus and Alertmanager | MEASURED on mock workload |
| Hang drill | `drill hang` | Hang row in `out/repro/drill-hang/results.md`. Original missed run is a separate record. | [Drill history](../evidence/drills.md) | Minutes | Prometheus and Alertmanager | MEASURED on mock workload |
| Latency drill | `drill latency` | Latency row in `out/repro/drill-latency/results.md` | [Recorded drill timings](../evidence/drills.md) | Minutes | Prometheus and Alertmanager | MEASURED on mock workload |
| Tenant-flood drill | `drill tenant-flood` | Tenant-flood row in `out/repro/drill-tenant-flood/results.md` | [Recorded drill timings](../evidence/drills.md) | Minutes | Prometheus and Alertmanager | MEASURED on mock workload |
| Exporter-down drill | `drill exporter-down` | Exporter-down row in `out/repro/drill-exporter-down/results.md` | [Recorded drill timings](../evidence/drills.md) | Minutes | Prometheus and Alertmanager | MEASURED on mock workload |
| Daily budget, retry hint and rollover | `python -m pytest -q tests/test_tenant_quotas.py` | Quota fixture results | [Gateway quota code](../../gateway/app.py) | Seconds | None | SYNTHETIC |
| Protected tenant median and tail latency | `fairness` | Median and tail columns in `out/repro/fairness/results.md` | [Fairness table](../evidence/fairness.md) | Seconds to minutes | None | MEASURED on mock workload |
| Protected tenant success and served share | `fairness` | AIML success and served/offered columns in the same report | [Fairness table](../evidence/fairness.md) | Same run | None | MEASURED on mock workload |
| Flooding tenant rejections and served share | `fairness` | CSE rejections and served/offered columns in the same report | [Fairness table](../evidence/fairness.md) | Same run | None | MEASURED on mock workload |
| Daily tenant aggregation | `python scripts/usage_report.py out/repro/fairness/gateway.jsonl --out out/repro/usage --mock` | `out/repro/usage/usage.md` and CSV alongside it | [Usage record](../evidence/usage.md) | Seconds | None | MEASURED on mock workload |
| Historical B200 serving measurements | Historical record only for measurement. For the model replay use the next row. | Pinned sweep CSVs retained in Git history | [Historical fit report and provenance](../f1_fit_report.md) | Record review | B200 for a new measurement | MEASURED |
| F1 candidate selection score | `python -m twin.f1_nested --lock-out out/repro/f1_lock.json` | `inner_median_ape` in the generated lock | [Candidate lock](../../configs/f1_deployment_lock.json) · [RESULTS](../RESULTS.md#twin-features) | Seconds to minutes | Full Git history | MODELED |
| F1 T4 leave-one-shape-out | See T4 reconstruction below | Median APE and verdict in generated `t4_validation.md` | [T4 validation](../evidence/t4_validation.md) | Seconds | None for refitting. T4 for new measurements. | MODELED on MEASURED input |
| F2 T4 breach calls | `python scripts/t4_breach_backtest.py 3` | Caught, missed, false alarms and correct clears | [T4 backtest](../evidence/t4_backtest.md) | Seconds | None | MODELED versus MEASURED |
| F2 historical backtest | `python -m twin.f2_backtest --json out/repro/f2_backtest.json` | JSON summary and per-fold verdict rows | [Backtest report](../evidence/f2_backtest.md) · [Committed predictions](../evidence/f2_backtest.json) | Seconds to minutes | Full Git history | MODELED versus MEASURED |
| F3 zero-excess and breach cases | See F3 reproduction below | Original zero shares and the separate breach case's ranked shares | [Known-answer output and recipe](../evidence/f3_known_answer.md) | Seconds | Full Git history | MODELED on SYNTHETIC inputs |
| F4 onset forecasting negative result | `python -m twin.f4_v2 --data data/BurstGPT_1.csv --out out/repro/f4.md` | Retest onset diagnostics and validation alarm-rule statement | [Forecast report and trace recipe](../f4_v2_results.md) | Minutes | Pinned external CSV and existing analysis dependencies | MODELED |

### Risky proposal

```sh
git show 44b7b0f5e08e95295a5b375030c69e593f364979:changes/2026-12-15-DEMO-raise-concurrency-64.json > out/repro/risky.json
python scripts/f2_gate.py out/repro/risky.json --audit out/repro/f2-audit.sqlite
```

See the [recorded proposal provenance](../evidence/submission_checks.md) if the proposal commit is missing locally.

### T4 reconstruction

The committed excerpts are sufficient for the refit. The archive below packages those excerpts and uses the committed capacity line as the log fixture. It does not recreate the original raw archive or its checksum. [Sweep provenance](../evidence/t4_sweep/README.md)

```sh
mkdir -p out/repro/t4-input
cp docs/evidence/t4_sweep/manifest.json docs/evidence/t4_sweep/points_*.csv out/repro/t4-input/
cp docs/evidence/t4_sweep/kv_capacity_line.txt out/repro/t4-input/vllm.log
python -m zipfile -c out/repro/t4.zip out/repro/t4-input
python -m twin.t4_refit out/repro/t4.zip --out-dir out/repro/t4-report
```

### F3 reproduction

Extract the committed snippet and apply the preregistered substitutions. The values come from the [known-answer protocol](../evidence/f3_known_answer.md).

```sh
sed -n '/^```python$/,/^```$/p' docs/evidence/f3_known_answer.md | sed '1d;$d' > out/repro/f3-original.py
sed 's/mechanism_id="fairness-mock-wave-proxy"/mechanism_id="fairness-mock-wave-proxy-breach"/; s/^aiml_slo = historical.*/aiml_slo = 0.18/' out/repro/f3-original.py > out/repro/f3-breach.py
PYTHONPATH=. python out/repro/f3-original.py
PYTHONPATH=. python out/repro/f3-breach.py
```
