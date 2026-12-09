# T6 twin audit store

`twinloop/audit.py` defines the backend protocol and a versioned SQLite implementation for verdicts, recalibrations and events. The append API accepts JSON payloads, and filters use bound parameters. SQLite triggers reject update, delete and replacement of existing rows. Tests use an injected clock and a temporary database.

Files: `twinloop/audit.py`, `tests/test_twinloop_audit.py`. G14 local and G15 durable audit evidence. Five cases each ran 20 times: `100 passed in 2.46s`. Windows full suite: `151 passed, 1 skipped in 16.12s`. F2 wiring, recalibration wiring and Linux verification are pending. No dependency added.
