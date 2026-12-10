# Local monitoring stress test for IN-29

The harness starts the pinned Prometheus 3.5.0 and Alertmanager 0.28.1 processes and the incident receiver on laptop loopback. It uses synthetic Prometheus histogram counters for all four BurstGPT groups and both probe labels. No credentials or external receiver URLs are needed.

```powershell
python -m eval.monitoring_stress --prometheus <prometheus.exe> --alertmanager <alertmanager.exe> --out <new-output-directory>
```

The test uses the existing rule renderer, thresholds, probe exclusion, Watchdog checker, and review candidate inhibition rules. It sets compression to 10,000 so all burn windows use the existing 30-second floor. The harness uses one-second scrapes and evaluation, a two-second Prometheus resend delay, and shorter Alertmanager notification and incident quiet timers. This settings profile exercises delivery and lifecycle behavior over four rotations of page, ticket, info and healthy traffic. Production notification timing is a separate check.

1. Hold production counters healthy while probes report only misses. Verify that no burn alerts arrive.
2. Rotate severity across all four groups. Check Prometheus firing state, same-group Alertmanager inhibition, and highest-tier notifications. Restore healthy traffic and require a matching resolution for each delivered episode.
3. Return HTTP 503 after committing the first burn webhook. Require an Alertmanager retry, then send 32 concurrent copies of that delivery. Verify unique receipt IDs and a single timeline entry per unique alert episode.
4. Return HTTP 503 at the local Watchdog endpoint until the heartbeat checker declares the capture stale. Restore delivery and require a fresh firing Watchdog and a healthy checker result.
5. Reopen the incident database and check the stored firing and resolution counts and final incident states.

The first attempt hit the harness's 45-second startup deadline before an initial Watchdog arrived with the default Prometheus resend delay. The rerun set a two-second resend delay in the laptop harness. The serving configuration and SLO thresholds were unchanged.

Still open on the reviewed deployment: real scrape identity and sample timing, real production alert transitions and delivery latency, external paging and heartbeat provider notifications, and correlation into recorded replay evidence. The synthetic run exercises Webhook/Watchdog delivery via loopback. It does not measure B200 performance.

The Windows run completed 215 scrapes and persisted 156 incident webhook receipts. The SQLite timeline contained 24 firing and 24 resolved alert events across all 12 group and severity pairs. One incident spanned the rotations under the quiet-window guard and closed after the last episode resolved. The Watchdog checker detected the gap after five rejected deliveries, then recovered. The longest successful heartbeat receipt gap was 11.352 seconds, above the nine-second stress-test timeout.

[Stress output and SQLite reconciliation](monitoring-stress-output.txt) · [Full pytest](monitoring-stress-windows-pytest.txt) — 181 passed in 14.15s with both native validators available.
