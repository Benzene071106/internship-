# NotifierRejectingAlerts

**Meaning:** the notifier refused at least one request in the last 5 minutes because of its key. If it was Alertmanager's, **alerts are reaching nobody**. This page may not arrive either, because it takes the same path. Look at Alertmanager and Grafana directly until it is solved.

1. Which kind? `sum by (reason) (increase(incident_api_rejections_total[5m]))`: `missing` = no key sent, `unknown` = wrong or removed key, `scope` = a person's key used for alerts, or the other way round.
2. Is it Alertmanager? Its log then shows failed notifications with status 401 or 403. If it shows none, a person or a script used a bad key, and alerts are safe.
3. Compare the key file that Alertmanager reads (`credentials_file`) with the notifier's `keys_file`. The notifier stores the SHA-256 of the key, so compare digests: `tr -d '\n' < <credentials_file> | sha256sum`.
4. If they differ, make a new key with `python -m incidents.auth new alertmanager --scope alerts --file <keys_file>`, and put it into Alertmanager's file.
5. Send a test alert and see it arrive. Then read Alertmanager's list of firing alerts for what was missed.
