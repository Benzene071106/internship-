# IncidentStoreFailing

**Meaning:** the notifier could not read or write its incident file, or could not write a postmortem draft, in the last 5 minutes. Alerts still go out, from memory. If the notifier restarts now, the changes since the failure are lost.

1. **Do not restart the notifier yet.** Save what it holds: `curl -s -H "Authorization: Bearer <your key>" 127.0.0.1:8010/incidents > incidents.json`.
2. Which one? `incident_store_failures_total` is the SQLite file (`state`), `incident_postmortem_failures_total` the folder `postmortems`. Both paths are in the notifier's YAML.
3. Is the disk full? `df -h` on that folder. This is the usual cause.
4. If not, check that the folder exists and that the notifier's user may write to it. Only one notifier may use the file.
5. A file named `<name>.unreadable-<time>` means that the store was damaged at a start, and the notifier began with an empty one. Keep that file, and see [backup and restore](../data.md#backup-and-restore).
6. The notifier writes a row again when its incident changes. Acknowledge an open incident to test it.
