# DGX Prometheus example

The example scrapes node_exporter, the NVML exporter, and the vLLM metrics endpoint on the DGX loopback interface. The vLLM job is read-only and fetches `/metrics` every 15 seconds. Point remote write at the deployment's Prometheus ingestion URL and keep the metrics write token in the external file referenced by `password_file`. [Example configuration](prom.example.yml) · [DGX telemetry record](../../docs/evidence/real_telemetry.md)

From the repo root, run `python scripts/check_vllm_scrape.py http://PROMETHEUS_HOST:PROMETHEUS_PORT`.
Use the reachable Prometheus base URL. The check does not send generation requests.
Read the current-series results and the list of Fleet panels without vLLM data.

## Fleet view for the shared DGX

Import [the DGX Fleet JSON](dashboards/fleet.json) in Grafana and select the Prometheus source that receives DGX remote write. Open **Ops | Fleet (DGX host and GPU)**. It shows the host and NVML sources available on the shared DGX. [Dashboard reading guide](../../docs/dashboard_guide.md)

## Grafana Cloud fleet dashboard (four pillars, live data only)

`monitoring/dgx/dashboards/fleet_cloud.json` is the dashboard published as **Ops | Fleet** (uid `ops-fleet`) in Grafana Cloud on 17 Dec 2026. It is organised by the four Track 5 pillars and uses only the metrics this DGX sends (`job="node"` and `job="nvml"`), so no panel waits for a source that is not connected:

1. **Unified observability:** CPU, memory, disk, network, GPU utilisation, GPU memory, power, temperature and clock, plus vLLM requests running and waiting, KV cache use, time to first token p95 and finished requests per second.
2. **Proactive operations:** time until disk, host memory and GPU memory run out at the current trend, projections (dashed), and GPU clock throttling.
3. **Incident management:** live state of the twelve Ops Pre-flight alert rules (nine host and GPU, three vLLM), host and exporter availability, and the response steps.
4. **Resource governance:** the measured-run gate (the same 2048 MiB and 30% limits as `scripts/dgx_fairness.sh`) over time, the share of the day the GPU was free, and the tenant policy with its measured B200 effect.

The alert rules come from `monitoring/dgx/cloud_rules.py` and live in the Grafana folder **Ops Pre-flight**. Firing rules follow the stack's default notification policy. Regenerate the dashboard with `python monitoring/dashboards/build_cloud.py <ALERT_FOLDER_UID>`. Gateway, vLLM and notifier panels stay in the Docker demo dashboard, where those services run.

### Turning on the GPU fault rules

`GPUHardwareError` and `GPUUnreadable` need the exporter version that counts XID errors. Restart the NVML exporter from a current checkout, check that `curl -s 127.0.0.1:9400/metrics` lists `nvml_gpu_readable`, then import the two rules from `cloud_rules.py`. With an older exporter, `GPUHardwareError` still works on ECC counts and `GPUUnreadable` stays silent. They were not live when this was written. [Runbook](../../docs/runbooks/GPUHardwareError.md)

### Turning on the vLLM panels and rules

The DGX Prometheus must scrape vLLM. Add the `vllm` job from `prom.example.yml` (`127.0.0.1:8000/metrics`, 15 s) to the live user-level Prometheus config and reload it; it is read-only. Check with `python scripts/check_vllm_scrape.py` and a Grafana query for `vllm:num_requests_running`. Then re-import `dashboards/fleet_cloud.json` and the three `VLLM*` rules from `cloud_rules.py`.

vLLM runs only while a measured run serves, so the vLLM panels read "No server running right now" otherwise and the rules treat missing data as OK. Do this between measured runs, not during one, so the scrape never touches timed cells.
