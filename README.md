# twinpipe — response curves + policy sandbox for the Causal Twin

## Real vs synthetic evidence

| Component | Evidence type | Scope |
|---|---|---|
| Host and accelerator telemetry | MEASURED | Read-only DGX metrics sent to Grafana Cloud. [Telemetry](docs/evidence/real_telemetry.md) |
| Historical serving sweep | MEASURED | Provisional shared B200 measurements. [Fit report](docs/f1_fit_report.md) |
| Gateway demo | SYNTHETIC | Laptop traffic sent through the gateway to a CPU mock. [Demo](monitoring/demo/README.md) |
| Gateway tracing | MEASURED | OTLP export verified on laptop with the mock backend. [Verification](docs/evidence/submission_checks.md) |
| Predictive alert tests | SYNTHETIC | Resource trends evaluated in Prometheus tests. [Rules and lead times](docs/proactive_ops.md) |
| Incident drills | MEASURED | Detection and resolution timings from CPU mock faults. [Drills](docs/evidence/drills.md) |
| Tenant fairness and usage | MEASURED | Gateway admissions, latencies and accounting under CPU mock load. [Fairness](docs/evidence/fairness.md) · [Usage](docs/evidence/usage.md) |
| Response curves and pre-flight | MODELED | Candidate model and verdicts derived from historical measurements. [Pre-flight](docs/f2_preflight.md) |
| Attribution | MODELED | Shapley counterfactuals distribute predicted excess. [Attribution](docs/f3_blame.md) |
| Forecast evaluation | MODELED | Onset scoring uses formula-generated latency on BurstGPT FIT arrivals. [Forecast evidence](docs/f4_v2_results.md) |

Track 5 lets operators compare admission policies before applying them. The quickstart compares model predictions with CPU-mock measurements.

On the real-vLLM T4 runs (**MEASURED**), the burst cap cut AIML TTFT p95 from a baseline range of 0.501–0.671 s to a capped range of 0.065–0.069 s. Inter-token and end-to-end latency rose. End-to-end p95 rose by 10.6% and 34.0% at the two lower floods and by 77.9% at the highest flood. The cause is unknown. On the DGX B200 (**MEASURED**, one session, Qwen3-32B-FP8, 128-token requests), the cap lowered AIML end-to-end p95 by 37.2% at flood 100 and 50.3% at flood 150, while the flooding tenant was served only 8.0% and 5.3% of its offered requests. Repeated three times with distinct prompts (no shared prefix cache), the cap lowered AIML end-to-end p95 by 39.6% to 48.5% at flood 100, 44.4% to 56.1% at flood 150 and 67.9% to 75.2% at flood 300, while the flooding tenant was served only 8.0%, 5.3% and 2.7% of its offered requests (raw archives committed). [T4 fairness evidence](docs/evidence/t4_fairness.md) · [DGX B200 fairness evidence](docs/evidence/dgx_fairness.md) · [Distinct-prompt evidence](docs/evidence/dgx_fairness_distinct.md)

Submission deadline: Friday, 18 December 2026, 8:00 a.m. [Final checklist](docs/submission/final_checklist.md)

```
 ┌────────────┐   ┌──────────┐   ┌───────────────┐   ┌────────────┐   ┌──────────┐   ┌──────────┐
 │ 1. sweep   │──▶│ 2. fit   │──▶│ 4. simulate   │──▶│ 6. validate│──▶│ 7. report│
 │ (measure   │   │ (curves =│   │ (predict each │   │ (predicted │   │ (md +    │
 │  the GPU)  │   │ mechanism│   │  policy)      │   │  vs real)  │   │  charts) │
 └────────────┘   └──────────┘   └───────────────┘   └────────────┘   └──────────┘
                                   ▲        ▲               ▲
                     ┌─────────────┘        │               │
              ┌──────────────┐      ┌──────────────┐  ┌──────────────┐
              │ 3. traffic   │      │ policy YAML  │  │ 5. replay    │
              │ (synthetic or│      │ (caps,       │  │ (enforce the │
              │  imported)   │      │  priority,   │  │  policy for  │
              └──────────────┘      │  windows)    │  │  real)       │
                                    └──────────────┘  └──────────────┘
```

## Reviewer demo

Use a **full clone**. The F1 recipe reads the saved sweep with `git show` at commit `13158109`, so the commit must be available locally. Clones made with `--depth` or source ZIPs may lack it.

Windows PowerShell:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev,online,stress,tracing]" aiohttp prometheus_client
.\.venv\Scripts\python.exe scripts/demo.py
```

Linux (install Python venv support for your distribution first, such as `python3-venv` on Debian-based systems):

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev,online,stress,tracing]" aiohttp prometheus_client
.venv/bin/python scripts/demo.py
```

The demo writes one overview to `out/demo/summary.md` and retains each run's logs, F2 decisions and audit, synthetic F3 and F4 outputs, historical sweep heatmap, and replay JSONL below `out/demo/`. Steps use local files and a CPU-only fixture. Any step failure makes the command exit nonzero.

- [F1 protocol](docs/f1_clean_confirmation_protocol.md)
- [F2 preflight](docs/f2_preflight.md)
- [F3 blame](docs/f3_blame.md)
- [F4 forecasting](docs/f4_trend.md)
- [Spatial analysis](docs/spatial.md)
- [Replay operator stream](docs/replay_stream.md)
- [Known limits](docs/known_limits.md)
- [Hardening roadmap (not implemented)](docs/roadmap_hardening.md)
- [Fleet dashboard reading guide](docs/dashboard_guide.md)

## Reviewer walkthrough

Run these from the repository root in the `.venv` environment (with `aiohttp` and `prometheus_client` installed) from the Reviewer demo section above. See the [submission results](docs/RESULTS.md) for evidence and limitations.

| Area | Command | Output and evidence type |
|---|---|---|
| Integrated twin demo | `python scripts/demo.py` | `out/demo/summary.md`, audit and replay artifacts. F3, F4, and playback use synthetic fixtures. The heatmap comes from the historical B200 sweep, and F2 uses a model fitted on that history. |
| Unified observability | `docker compose -p ops-preflight-demo -f monitoring/demo/compose.yml up --build -d` | Fleet Grafana, Prometheus, and Jaeger. The real gateway observes synthetic requests to a CPU mock. See [local dashboard URLs and stop command](monitoring/demo/README.md). |
| Proactive operations | `python scripts/f2_gate.py` | Verdicts on stdout and decisions in `out/f2-gate/audit.sqlite`. Predictions are modelled from historical measurements. The [predictive alert tests](docs/proactive_ops.md) separately use synthetic Prometheus series. |
| Incident management | `python scripts/drills.py --out out/reviewer-drills` | `results.md`, `results.json`, and notification timelines under `out/reviewer-drills/`. Times are measured with the mock backend on CPU; the production-rule drills take about 3–4 minutes each. Put Prometheus and Alertmanager on PATH and choose a fresh output directory for each run. |
| Resource governance | `python scripts/fairness.py --out out/reviewer-fairness` | `results.md` and `gateway.jsonl` with CPU mock timings, success and rejection counts. Use a fresh output directory. Convert the log to per-tenant Markdown and CSV with the [usage reporting script](scripts/usage_report.py). |

## Quick start (no GPU needed)

Use your project virtual environment and run the demo with its loopback port free. For the port option, see `python -m twinpipe demo --help`.

```bash
pip install -e ".[dev,online,stress,tracing]" aiohttp prometheus_client
python -m twinpipe demo          # ~7 min (on POSIX/Linux; use python3 if needed): sweep, fit, simulate, replay, validate, report
python -m pytest -q tests        # full test suite (may take ~1-2 min)
```

The demo runs against a **mock server** (`twinpipe/mock_server.py`). It imitates
vLLM's API, metrics names, continuous batching, KV-cache limits and preemption,
but its numbers are invented. It exists to test the pipeline, **not** to say
anything about real GPUs. Results land in `runs/demo/report.md`.

## What the demo shows (mock server, 819 requests over 60 s)

This is example output from a CPU-mock run. Timings and prediction-band coverage vary between runs. Use your generated report for the current values.

| | Baseline | Burst cap |
| --- | --- | --- |
| AI Tutor TTFT p95, predicted | 19.1 s | 0.90 s |
| AI Tutor TTFT p95, measured | 19.6 s | 1.25 s |
| CSE batch last request done, predicted / measured | 48 s / 49 s | 58 s / 67 s |
| Measurements inside the predicted band | 100% | 100% |

Two findings worth knowing before using it for real:

- Reading the curves at the **batch's mean prompt length** (`--mix inflight`, default)
  cut baseline TTFT error from 17% to 4% compared with using each request's own length,
  because short requests wait behind long prompts being processed alongside them.
- Under a cap, the sandbox still **under-predicts how long the capped batch waits**
  (27 s predicted vs 39 s measured). The band covers it, but expect optimistic
  central estimates for capped work until this is improved.

## Fitting from B200 measurements

From a source checkout with `pip install -e .`, convert the B200 sweep CSVs and fit the curves:

```bash
python -m twinpipe import-b200 --points /path/to/sweep/points_*.csv --out runs/b200
python -m twinpipe fit --run runs/b200
```

Use the point files from one model and sweep. Invalid levels stay in the B200
CSV and are excluded by the conversion. When an export lacks ITL p50, the
importer uses its ITL mean as a proxy and marks that row with
`itl_p50_source=mean_fallback`.

Set `OPS_API_KEY` in your environment if a remote or authenticated endpoint requires a bearer/API key (not needed for local files).

## Running against vLLM

You need no root. Run it on the vLLM host or anywhere that can reach its port.

```bash
python -m venv .venv && source .venv/bin/activate  # POSIX; on Windows PowerShell use: .\.venv\Scripts\Activate.ps1
pip install -e ".[gpu]"           # gpu extra = pynvml readings, optional

# 1. Fill in the labels in configs/sweep_vllm.yaml (model, precision, vLLM version ...).
# 2. Sweep ONLY inside an approved idle window. `nice` keeps the client polite.
# On Linux/macOS you can prefix `nice -n 10` to keep load polite.
python -m twinpipe sweep --config configs/sweep_vllm.yaml --out runs/vllm-run
python -m twinpipe fit --run runs/vllm-run

# 3. Traffic: import a real gateway log, or start with the synthetic burst day
python -m twinpipe traffic import --log gateway.jsonl --name monday \
       --tenant-map configs/tenant_map.example.yaml --out runs/vllm-run/traffic.jsonl

# 4. Predict
python -m twinpipe simulate --run runs/vllm-run \
       --policy baseline --policy configs/policies/burst_cap.yaml --slos configs/slos.yaml

# 5. Measure (sends real load: approved window only)
python -m twinpipe replay --run runs/vllm-run --base-url http://127.0.0.1:8000 \
       --policy baseline --policy configs/policies/burst_cap.yaml --slos configs/slos.yaml

# 6-7. Compare and report
python -m twinpipe validate --run runs/vllm-run
python -m twinpipe report   --run runs/vllm-run
```

Safety guards in the sweep config stop climbing to higher load when the error
rate passes `abort_error_rate` or TTFT p95 passes `abort_ttft_p95_s`.

## What each stage does

| Stage | Input | Output | Key idea |
| --- | --- | --- | --- |
| `sweep` | sweep YAML, live server | `sweep_points.csv`, `sweep_requests.csv` | Keep exactly *c* requests in flight; record TTFT, ITL, throughput, KV-cache %, queue, preemptions |
| `fit` | sweep points | `mechanism.json` | Monotone log-log curves per request shape, held-out error, knee |
| `traffic` | YAML or gateway log | `traffic.jsonl` + `.meta.json` | Every request tagged with department and workload |
| `simulate` | mechanism, traffic, policies | `predicted/<policy>.json` | Step-by-step replay through the policy gate and the curves, 20 Monte Carlo runs for a p10–p90 band |
| `replay` | traffic, policies, live server | `measured/<policy>.json` | Same gate code enforces the policy for real |
| `validate` | predicted + measured | `validation_<policy>.json` | Error per metric, and whether the measurement fell inside the band |
| `report` | everything | `report.md`, charts | One page for the ops team |

## Gateway API-key authentication

For an authenticated gateway, copy the local compatibility config next to `configs/gateway.yaml`, set `auth: required` or omit the auth field, and add the tenant entries. The checked-in `configs/gateway.yaml` explicitly uses `auth: "off"` for the existing demos and benchmark clients. Startup warns in off mode.

Generate a key with `python -m gateway.keys new <tenant>` from a private terminal. Supply the displayed bearer key to the client without saving or logging the plaintext. Add only the YAML digest entry to the gateway configuration. For an existing tenant, append the generated key item under its existing `keys` list. Tenant scopes default to `infer`. Clients send an Authorization bearer header. A supplied `X-Group` must match the authenticated tenant exactly.

Add a replacement key before retiring the old one. Lifecycle timestamps use an explicit timezone. To revoke a key, set `revoked_at` or remove its item, then atomically replace the configuration file. The gateway checks for tenant changes every five seconds. Failed reloads retain the previous configuration, increment `gateway_auth_reload_failures_total`, log a generic error, and retry at the next check. Revocation applies to subsequent requests. Changing auth mode requires a restart.

Keep `/metrics` and `/health` on a private network. These endpoints do not require a tenant key. Authenticated quota recovery uses only request records written in authenticated mode. When switching from `auth: off` to `auth: required`, the gateway ignores earlier unauthenticated usage rows. That day's budgets reset once for tenants with only unauthenticated usage. `OPS_API_KEY` remains the separate upstream vLLM credential.

## Operating it

[Readiness checklist](docs/readiness.md) · [On-call guide](docs/on_call.md) · [Alerts](docs/alerts.md) · [Threat model](docs/threat_model.md) · [Architecture decisions](docs/architecture_decisions.md) · [Several replicas and Kubernetes](docs/kubernetes.md)

## Ops Console authentication

Set `OPS_CONSOLE_KEYS_FILE` to a private, read-only file provisioned outside the repository. Each nonblank line is `<role> <tenant-or-dash> <sha256hex>`. Use a dash for access across tenants. `python -m console.keys new operator --file <path>` prints a new key once and appends its digest line (`--tenant <name>` limits it to one tenant). Keep plaintext keys out of the file and logs. The Compose demo is the exception: it prints a throwaway key to its own container log. Without a configured key file, protected routes deny access.

Use an `Authorization: Bearer` header for API clients. Viewers can use GET, while operators can also use What-if and Blame. Admins can use all methods. Tenant-scoped keys see only their tenant's metrics, alerts and SLOs. Their What-if calls use their own tenant. Fleet-wide aggregates and the cross-tenant synthetic Blame fixture are restricted to unscoped keys. Curves contain shared model evidence.

For browser access, open `/login` on the Console origin and enter your key. Browser sign-in requires HTTPS (or a browser that treats localhost as secure) because the session cookie is Secure and `__Host-` prefixed. `POST /login` returns a CSRF token for cookie-authenticated mutations via `X-CSRF-Token`. The dashboard only reads data. The page also offers single sign-on when [OIDC](docs/oidc.md#browser-sign-in-for-the-console) is configured. Sign out (`POST /logout`) ends the session on the server. A session also expires after one hour.

Replace the key file atomically to rotate or revoke keys. The Console checks it every five seconds. It retains the last good keys on reload errors and invalidates sessions for removed or changed keys after a successful reload. The public `GET /healthz` exposes `console_auth_rejections_total` and `console_auth_reload_failures_total` in Prometheus text format. The Prometheus credential stays server-side.

## Authentication audit and file-backed secrets

Set `OPS_AUDIT_LOG` to a file in a private writable directory to record authentication rejections and key reload outcomes from the gateway or the Console. Use a separate file for each service. Entries use fixed event labels and anonymous, service, or authenticated actors. For the gateway, only scope and group-mismatch rejections include a tenant. The Console also records sign-in and sign-out, and its actors are a role with an optional tenant, such as `viewer` or `operator:alpha`. Successful requests are not recorded. Both services log a generic message if a write fails. Use directory ACLs on Windows and a private directory on Unix, where the audit file uses mode `0600`.

Each service records at most one rejected request per reason and actor each second per process. Metrics count suppressed records, dropped records, successful rotations, and failed rotations. Reload records bypass throttling. If rotation fails, the service retries on the next write. It can temporarily exceed the cap to preserve reload records. If the active file itself is unwritable, reloads wait in process memory and can be lost if the process exits.

Segments rotate at `OPS_AUDIT_MAX_BYTES` (default 64 MiB) with `OPS_AUDIT_KEEP` older files (default 5). A sustained flood lasting about `OPS_AUDIT_KEEP` rotation periods can push legitimate events out of the kept files. Ship rotated segments off the host before they age out. Rotation bounds disk use when it succeeds.

Run `python -m audit.verify <file>` on a finished log or stable snapshot. Pass `--prev-head <hash>` for a rotated segment using the saved head of its predecessor. Save each verified head hash and record count independently, then verify them again with `--expect-head <hash> --expect-count N`. The unkeyed chain detects accidental damage and partial edits by someone who does not rewrite the whole file. Removing complete records from the end goes undetected without a saved checkpoint. Someone who can write the file can recompute the entire chain. The Console reports its audit counters (`console_audit_*`) on `/healthz`. No alert rule covers them yet, because the demo Prometheus does not scrape the Console.

The gateway, replay, cross-check, and Twinpipe client accept `OPS_API_KEY_FILE`. The Console accepts `PROM_PASSWORD_FILE`, and the monitoring stack accepts `OPS_HC_URL_FILE`. Notifier webhook URL and SMTP settings named in the notification configuration accept a corresponding `_FILE` variable. Set only the original setting or its file variant. Files are read without trailing newlines. Keep them outside the repository.

For the separate local TLS Compose configuration and key-file setup, see the [deployment guide](monitoring/deploy/README.md).

## Terms

- **TTFT** – time to first token: how long a user waits before the answer starts.
- **ITL** – inter-token latency: time between tokens once the answer is streaming.
- **In flight / concurrency (c)** – requests sent to the server and not yet finished.
- **Knee** – the load beyond which more requests barely raise throughput but latency shoots up.
- **Mechanism** – the twin's measured rule for how the GPU node reacts to load (`mechanism.json`).
- **Policy gate** – the admission rules in front of the server: caps, priorities, time windows.
- **Held-out (leave-one-out) error** – drop one measured point, refit, predict it; average the misses.
- **Band** – the p10–p90 range of the prediction across Monte Carlo runs.

## Policy file

```yaml
name: burst-cap
default_priority: 5
global_max_inflight: null          # optional cap on everything
rules:                              # first matching rule wins
  - match: {tenant: AIML, workload: ai-tutor}
    priority: 10                    # higher = served first
  - match: {tenant: CSE, workload: batch-eval}
    max_inflight: 16
    priority: 1
    windows: ["09:00-17:00"]        # wall clock = traffic start_clock + ts; overnight OK
```

**Lesson the sandbox already teaches:** a priority rule with no cap anywhere does
nothing. The gate admits every request straight away, so nothing ever waits at
the gate where priority could act, and the server's own queue knows nothing about
tenants. `priority-only` predicts exactly the same as `baseline` in the demo.

## Gateway log format for `traffic import`

One JSON object per line. Field names are configurable in code; defaults:

```json
{"ts": "2026-12-07T10:30:01Z", "department": "key-cse-research", "workload": "batch-eval",
 "prompt_tokens": 812, "max_tokens": 64}
```

`ts` may be ISO time or epoch seconds. `--tenant-map` turns API keys into departments.

## Model assumptions (state these when presenting)

1. The server is a black box described only by the curves; `c` = requests in flight.
2. A request's TTFT is read at the load present when it is admitted; its token rate is
   re-read every step, so it slows when load rises.
3. Noise is log-normal with the spread implied by the p50/p95 curves.
4. Curve uncertainty comes from the held-out error; each Monte Carlo run scales the
   curves by a factor drawn from it.

## Limits

- Curves are valid only for the exact model, precision, vLLM version and settings
  they were measured on. Change any of them → re-sweep (labels are stored for this).
- Load above the highest measured concurrency is **extrapolated** and flagged in the
  prediction notes. Extend the sweep if this share is large.
- Prompt mixes very different from the swept shapes reduce accuracy. Sweep shapes
  that resemble your real traffic.
- vLLM's prefix caching can make repeated prompts unrealistically fast; the load
  generator adds a random tag to each prompt to avoid this.
- The mock server is not vLLM. Demo numbers describe the mock server only.

## How this plugs into the platform

- `mechanism.json` is the `Mechanism` contract the twin service loads.
- `simulate` becomes the scenario-sandbox API behind the governance UI.
- `validate` results feed the twin health score.
- The same `PolicyGate` logic is meant to run in the real gateway, so what was tested
  is exactly what gets enforced.

## License

MIT. See [LICENSE](LICENSE). The vendored dashboard under `monitoring/demo/` keeps its own license.
