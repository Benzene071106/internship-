# Incident lifecycle review

IN-22. The Alertmanager receiver uses the repository's existing aiohttp dependency and listens only on 127.0.0.1:8010. It records valid webhook deliveries in SQLite, deduplicates alert episodes, and groups symptoms by a common `topology` label. A single-server deployment can use the default topology. Labels such as service, group and trace ID are retained when present. Resolve messages that arrive before their matching firing message prevent a stale firing from opening an incident.

Each topology has at most one active incident. Operators acknowledge and mitigate with a named note. A new firing during the quiet interval keeps the incident open. Resolution is evaluated on the next receipt or operator read after all known alerts resolve and the grace interval expires. Repeated deliveries remain in the receipt export for detection scoring, while duplicate transitions stay out of the incident timeline. The PIR draft leaves cause and conclusion for human review. The receiver has no dependency on a twin prediction.

From the Python environment used by the monitoring stack:

```bash
python -m monitoring.incidents --db incidents.sqlite3 serve
python -m monitoring.incidents --db incidents.sqlite3 list
python -m monitoring.incidents --db incidents.sqlite3 acknowledged 1 --actor operator --note "Investigating"
python -m monitoring.incidents --db incidents.sqlite3 mitigated 1 --actor operator --note "Impact stopped"
python -m monitoring.incidents --db incidents.sqlite3 pir 1
python -m monitoring.incidents --db incidents.sqlite3 export-alerts
```

The current Alertmanager incidents route points to http://127.0.0.1:8010/alerts. The export yields one JSON line per receipt using the detection scorer's received_ts/payload contract. Timeline alert entries refer to the source receipt and retain the original labels. Keep the SQLite file and any exported telemetry private.

Focused pytest reported 4 passed in 1.06 s before the final CLI refinements. The final Windows full suite reported 3 failed, 154 passed, 1 skipped in 21.06 s. All failures are the existing burn-rule tests that expect 6 alerts from a configuration now defining 12. The skip is promtool. Incident tests cover a real loopback webhook, duplicates, resolution ordering, restart persistence, topology grouping, missing telemetry and the quiet interval. Live Alertmanager delivery and the independent paging path still need a monitoring smoke check. Review and integration are pending.
