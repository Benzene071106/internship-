# The data is wrong, not the server

For `TelemetrySignalMissing`, `TelemetryFrozen`, `TelemetryContradicts`, `TelemetryImpossible`, `TelemetryGaps`, `ClockWrong` and `MonitoringFailing`.

**Meaning:** a source of metrics answers, but what it says cannot be trusted. Users may be fine. Until this is repaired, a quiet dashboard proves nothing, and an alert from the same source may be false. Do not change limits or restart the server because of numbers from it.

1. Read `job` and `instance`, and look at the source itself: `curl -s -m 5 http://<instance>/metrics | grep -v '^#' | sort | less`.
2. **Missing:** which metric is gone? The list is in the rule. After a vLLM upgrade, look for the new name in the output and change it in `monitoring/rules`, the dashboards and `twinloop`. Until then the KV cache, queue and stall alerts are blind.
3. **Frozen:** for `nvml`, `nvml_last_read_timestamp_seconds` says when the GPU was last read. Try `nvidia-smi` with a time limit: `timeout 10 nvidia-smi`. If it hangs too, the driver hangs, and the owner of the machine has to know. If it answers, restart the exporter.
4. **Contradicts:** compare the vLLM address in the Gateway's configuration with the one in `prometheus.yml`. Usually a server was moved and only one of the two was changed.
5. **Impossible:** a share above 1 is mostly a changed unit (percent instead of a fraction). Check the release notes, then every rule that uses the metric.
6. **Gaps:** look for a process that restarts again and again, a slow `/metrics` page (`scrape_duration_seconds`), or a bad network.
7. **Clock:** run `timedatectl` on the host. Its time service has to run. Do not replay logs from the wrong period through the twin.
8. **Monitoring fails:** open `/rules` and `/alerts` on Prometheus, and the log of Alertmanager. A failing rule shows its error there. Send a [test page](../paging.md#4-prove-it-and-keep-the-proof) afterwards.
9. Resolves by itself when the data is right again.
