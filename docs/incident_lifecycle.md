# Incident lifecycle

The notifier stores every incident in a SQLite file: `state` in its YAML, default `out/incidents.sqlite`. After a restart it reloads open incidents with their IDs, acknowledgements, assignees and timelines. It also remembers an incident that someone resolved while its alert was still firing, so the next webhook does not open a second one. Set `state: null` to keep incidents in memory only.

The store never blocks alerts. If a write fails, the notifier carries on from memory, counts the failure in `incident_store_failures_total` and writes the row again with the next change. If the file cannot be read at start-up, it is renamed to `<name>.unreadable-<time>` and the notifier starts empty. Run one notifier per file. A crash between storing an incident and sending its message loses that message, and the reminder or the acknowledgement deadline then covers it.

Configure `escalate_after_s` (default 300) and `postmortems` (default `out/postmortems`) in the notifier YAML. Scrape its `/metrics` for acknowledgement time, resolution time, and open incidents.

Read IDs from `GET /incidents`. Send `{"who":"operator"}` to the incident’s `ack` or `assign` endpoint. For `resolve`, also supply `note` with observed facts. Alertmanager can resolve an incident after all tracked alerts clear.

Run `python scripts/drills.py --drills 1` with Prometheus and Alertmanager on PATH for the quick CPU smoke. Omit `--drills` for all six faults. Choose a fresh `--out` path for another run. The drill harness uses synthetic alert rules and a mock metrics exporter process.
