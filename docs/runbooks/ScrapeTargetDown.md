# ScrapeTargetDown

In Grafana Cloud, `NVMLExporterDown` is this alert for the GPU exporter.

**Meaning:** Prometheus has not been able to read one source of metrics for 5 minutes. Users may not notice, but every alert built on that source is blind: without the NVML exporter there are no GPU alerts, without vLLM there are no KV-cache or queue alerts. For the job `gateway` it means that one of several Gateways is down and the others still serve.

1. Read `job` and `instance` in the alert, and ask that address for its metrics from the Prometheus host: `curl -s -m 5 http://<instance>/metrics | head`.
2. No answer: check that the process runs, and restart it if it is yours. On the DGX, stop and start only processes that you own.
3. An answer from its own host but not from Prometheus: a network rule or a changed address.
4. If the target was removed on purpose, remove it from the Prometheus configuration. Do not leave a silence without an end date.
5. While it is down, look at the source by hand: `nvidia-smi` for the GPU, the vLLM log for the model.
6. Resolves at the next successful scrape.
