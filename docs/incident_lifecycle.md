# Incident lifecycle

The notifier keeps active incidents and their IDs in memory. Configure `escalate_after_s` (default 300) and `postmortems` (default `out/postmortems`) in the notifier YAML. Scrape its `/metrics` for acknowledgement time, resolution time, and open incidents.

Read IDs from `GET /incidents`. Send `{"who":"operator"}` to the incident’s `ack` or `assign` endpoint. For `resolve`, also supply `note` with observed facts. Alertmanager can resolve an incident after all tracked alerts clear.

Run `python scripts/drills.py --drills 1` with Prometheus and Alertmanager on PATH for the quick CPU smoke. Omit `--drills` for all six faults. Choose a fresh `--out` path for another run. The drill harness uses synthetic alert rules and a mock metrics exporter process.
