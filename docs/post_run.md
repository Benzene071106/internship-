# Post-run pipeline

Run this offline from the repository root on the laptop after copying the finished queue folder. Keep the source folder and its manifest intact.

```powershell
$Run = 'out/copied/night-6a6847d'
$Results = 'out/post-run/night-6a6847d'
python scripts/post_run.py $Run --out $Results
```

Use a fresh output directory. The process has no GPU, server, or publish step. It reports the queue first, imports the completed Stage 0 sweep, builds the F1 mechanism, simulates the recorded traffic under the baseline policy, and calls the existing validator, F2 preflight and F3 attribution.

## Inputs to collect

| Input under the copied run | What it supplies |
|---|---|
| `queue_manifest.json` and `STATUS.md` | Terminal queue state, job and completed attempt paths, and the run's settings. |
| Completed `sweep` job | `points_*.csv` from its recorded summary, or `point.csv` from each recorded completed step. The default night queue does not include Stage 0. Arrange a run that includes it if this pipeline is required. Repeats and open-loop points do not substitute for the sweep. |
| `traffic.jsonl` and `traffic.jsonl.meta.json` | One recorded replay cohort in the existing twinpipe traffic format. The default queue does not produce this cohort. |
| `measured/baseline.json` | The existing twinpipe measured scenario result for policy `baseline`, from the same replay cohort. It needs the same traffic name, groups and request counts. Queue aggregate latencies do not supply this input. |
| `serving.json` | The reviewed serving fingerprint used for the fit, with `gpu_name`, `model`, `vllm_version`, `flags`, `max_num_batched_tokens`, `max_model_len` and `gpu_memory_utilization`. |
| `preflight_change.json` | The proposed `shape`, `concurrency`, `group` and `serving` configuration, in the same format as the F2 demo. Supply actual reviewed values. |

The launcher names missing inputs and exits nonzero. Do not fill gaps with demo data for a real run. F2 uses the fitted TTFT point estimate inside its observed shape and concurrency range. The fitted mechanism lacks the reviewed upper bound and throughput curve, so the existing gate may return `UNKNOWN`. F3 attributes modeled SLO excess on the supplied replay cohort.

Read the queue report in `queue/`, the fitted mechanism and baseline validation in `f1/`, and `f2.json`, `f2-audit.sqlite`, `f3.json` and `provenance.json` at the output root.

## Rehearsal

```powershell
$Run = 'out/copied/night-6a6847d-dry-run'
python scripts/post_run.py $Run --out 'out/post-run/rehearsal' --rehearsal
```

Rehearsal requires the same input schemas and actual recorded or synthetic fixture rows. It accepts dry or excluded runs, prefixes every delivered file and report heading with `REHEARSAL`, and puts the results in `functional-REHEARSAL` so measurement consumers reject the directory. A functional correctness queue typically lacks a completed sweep and cannot complete this chain by itself.
