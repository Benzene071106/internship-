"""Persist Alertmanager deliveries and manage incident timelines."""
import argparse
import asyncio
from contextlib import closing, contextmanager
from datetime import datetime
import json
import math
import sqlite3
import time

from aiohttp import web


SCHEMA = """
CREATE TABLE IF NOT EXISTS receipts (
    id INTEGER PRIMARY KEY, received_ts REAL NOT NULL, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY, topology TEXT NOT NULL, state TEXT NOT NULL,
    quiet_since REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_per_topology
ON incidents(topology) WHERE state <> 'resolved';
CREATE TABLE IF NOT EXISTS episodes (
    topology TEXT NOT NULL, identity TEXT NOT NULL, start REAL NOT NULL,
    ended REAL, incident INTEGER,
    PRIMARY KEY(topology, identity, start)
);
CREATE TABLE IF NOT EXISTS timeline (
    id INTEGER PRIMARY KEY, incident INTEGER NOT NULL, ts REAL NOT NULL,
    event TEXT NOT NULL, details TEXT NOT NULL
);
"""


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError("expected an ISO datetime")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("alert timestamps need a timezone")
    return parsed.timestamp()


def normalize(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("alerts"), list):
        raise ValueError("expected an Alertmanager alerts list")
    result = []
    for alert in payload["alerts"]:
        if not isinstance(alert, dict):
            raise ValueError("expected an alert object")
        labels = alert.get("labels")
        if (not isinstance(labels, dict) or not labels.get("alertname")
                or any(not isinstance(v, str) for v in labels.values())):
            raise ValueError("alerts need string labels including alertname")
        if labels["alertname"] == "Watchdog" or labels.get("probe") == "1":
            continue
        start = timestamp(alert.get("startsAt"))
        status = alert.get("status")
        if status not in ("firing", "resolved"):
            raise ValueError("unknown alert status")
        end = timestamp(alert.get("endsAt")) if status == "resolved" else None
        if end is not None and end < start:
            raise ValueError("alert end precedes its start")
        # Use a common topology label across gateway, vLLM and GPU rules.
        # Unlabeled signals form one group on a single-server deployment.
        topology = labels.get("topology") or "default"
        identity = json.dumps(labels, sort_keys=True)
        result.append((topology, identity, start, end))
    return result


class Store:
    def __init__(self, path, grace_s=30):
        if not math.isfinite(grace_s) or grace_s < 0:
            raise ValueError("resolution grace must be finite and nonnegative")
        self.path = path
        self.grace_s = grace_s
        with closing(sqlite3.connect(path)) as db:
            db.executescript(SCHEMA)

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            yield db

    @staticmethod
    def event(db, incident, now, event, **details):
        db.execute("INSERT INTO timeline(incident,ts,event,details) VALUES (?,?,?,?)",
                   (incident, now, event, json.dumps(details)))

    def settle(self, db, now):
        ready = db.execute(
            "SELECT id FROM incidents WHERE quiet_since IS NOT NULL AND state <> 'resolved'"
            " AND quiet_since <= ?", (now - self.grace_s,)
        ).fetchall()
        for row in ready:
            db.execute("UPDATE incidents SET state='resolved' WHERE id=?", (row["id"],))
            self.event(db, row["id"], now, "resolved")

    def ingest(self, payload, now):
        alerts = normalize(payload)
        with self.transaction() as db:
            receipt = db.execute("INSERT INTO receipts(received_ts,payload) VALUES (?,?)",
                                 (now, json.dumps(payload))).lastrowid
            self.settle(db, now)
            # Tombstones for resolved-first deliveries prevent stale firing from
            # opening an incident. Process resolutions first within a batch too.
            for topology, identity, start, end in sorted(alerts, key=lambda a: a[3] is None):
                episode = (topology, identity, start)
                previous = db.execute(
                    "SELECT ended, incident FROM episodes WHERE topology=? AND identity=? AND start=?",
                    episode,
                ).fetchone()
                if previous is not None:
                    if end is None or previous["ended"] is not None:
                        continue
                    incident = previous["incident"]
                    db.execute("UPDATE episodes SET ended=? WHERE topology=? AND identity=? AND start=?",
                               (end, *episode))
                    self.event(db, incident, now, "alert_resolved", receipt=receipt, labels=json.loads(identity))
                    if not db.execute("SELECT 1 FROM episodes WHERE incident=? AND ended IS NULL",
                                      (incident,)).fetchone():
                        db.execute("UPDATE incidents SET quiet_since=? WHERE id=?", (now, incident))
                    continue
                if end is not None:
                    db.execute("INSERT INTO episodes VALUES (?,?,?,?,NULL)", (*episode, end))
                    continue
                active = db.execute("SELECT id FROM incidents WHERE topology=? AND state <> 'resolved'",
                                    (topology,)).fetchone()
                if active:
                    incident = active["id"]
                    db.execute("UPDATE incidents SET quiet_since=NULL WHERE id=?", (incident,))
                else:
                    incident = db.execute("INSERT INTO incidents(topology,state) VALUES (?,'open')",
                                          (topology,)).lastrowid
                    self.event(db, incident, now, "opened")
                db.execute("INSERT INTO episodes VALUES (?,?,?,NULL,?)", (*episode, incident))
                self.event(db, incident, now, "alert_firing", receipt=receipt, labels=json.loads(identity))
        return receipt

    def advance(self, incident, state, actor, note, now):
        if state not in ("acknowledged", "mitigated") or not actor.strip() or not note.strip():
            raise ValueError("provide an operator and note for acknowledgment or mitigation")
        expected = {"acknowledged": "open", "mitigated": "acknowledged"}[state]
        with self.transaction() as db:
            self.settle(db, now)
            changed = db.execute("UPDATE incidents SET state=? WHERE id=? AND state=?",
                                 (state, incident, expected))
            if not changed.rowcount:
                raise ValueError(f"incident must be {expected}")
            self.event(db, incident, now, state, actor=actor, note=note)

    def draft(self, incident, now):
        with self.transaction() as db:
            self.settle(db, now)
            row = db.execute("SELECT * FROM incidents WHERE id=?", (incident,)).fetchone()
            if row is None:
                raise ValueError("unknown incident")
            entries = db.execute("SELECT ts,event,details FROM timeline WHERE incident=? ORDER BY id",
                                 (incident,)).fetchall()
            return {
                "incident_id": incident, "topology": row["topology"], "state": row["state"],
                "timeline": [dict(ts=e["ts"], event=e["event"], **json.loads(e["details"])) for e in entries],
                "cause": None, "conclusion": None, "human_review_required": True,
            }

    def list_incidents(self, now):
        with self.transaction() as db:
            self.settle(db, now)
            return [dict(row) for row in db.execute("SELECT * FROM incidents ORDER BY id DESC")]

    def export(self, *, include_ids=False):
        with closing(sqlite3.connect(self.path)) as db:
            for receipt_id, now, payload in db.execute("SELECT id,received_ts,payload FROM receipts ORDER BY id"):
                receipt = {"received_ts": now, "payload": json.loads(payload)}
                if include_ids:
                    receipt["receipt_id"] = receipt_id
                yield receipt


def create_app(store, clock=time.time):
    async def alerts(request):
        try:
            receipt = await asyncio.to_thread(store.ingest, await request.json(), clock())
        except ValueError as exc:
            raise web.HTTPBadRequest(text=str(exc)) from exc
        return web.json_response({"receipt_id": receipt}, status=202)

    app = web.Application()
    app.router.add_post("/alerts", alerts)
    return app


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    parser.add_argument("--grace-s", type=float, default=30)
    sub = parser.add_subparsers(dest="action", required=True)
    serve = sub.add_parser("serve")
    serve.add_argument("--port", type=int, default=8010)
    export = sub.add_parser("export-alerts")
    export.add_argument("--with-receipt-id", action="store_true")
    sub.add_parser("list")
    for action in ("acknowledged", "mitigated", "pir"):
        command = sub.add_parser(action)
        command.add_argument("incident", type=int)
        if action != "pir":
            command.add_argument("--actor", required=True)
            command.add_argument("--note", required=True)
    args = parser.parse_args(argv)
    try:
        store = Store(args.db, args.grace_s)
        if args.action == "serve":
            web.run_app(create_app(store), host="127.0.0.1", port=args.port)
        elif args.action == "export-alerts":
            for receipt in store.export(include_ids=args.with_receipt_id):
                print(json.dumps(receipt))
        elif args.action == "list":
            print(json.dumps(store.list_incidents(time.time()), indent=2))
        elif args.action == "pir":
            print(json.dumps(store.draft(args.incident, time.time()), indent=2))
        else:
            store.advance(args.incident, args.action, args.actor, args.note, time.time())
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
