# DGX Prometheus example

The example scrapes node_exporter, the NVML exporter, and the vLLM metrics endpoint on the DGX loopback interface. The vLLM job is read-only and fetches `/metrics` every 15 seconds. Point remote write at the deployment's Prometheus ingestion URL and keep the metrics write token in the external file referenced by `password_file`. [Example configuration](prom.example.yml) · [DGX telemetry record](../../docs/evidence/real_telemetry.md)
