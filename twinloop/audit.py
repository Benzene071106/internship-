"""Append-only records for twin verdicts, recalibrations and events."""
from contextlib import closing
from dataclasses import dataclass
import json
import math
from pathlib import Path
import sqlite3
from time import time
from typing import Callable, Literal, Mapping, Protocol


Kind = Literal["verdicts", "recalibrations", "events"]
TABLES = ("verdicts", "recalibrations", "events")
SCHEMA_VERSION = 1


@dataclass(frozen=True)
class AuditRecord:
    kind: Kind
    id: int
    timestamp: float
    mechanism_id: str
    subject: str
    payload: dict


@dataclass(frozen=True)
class AuditFilter:
    kind: Kind | None = None
    mechanism_id: str | None = None
    subject: str | None = None
    since: float | None = None
    until: float | None = None


class AuditStore(Protocol):
    def record_verdict(self, mechanism_id: str, subject: str, payload: Mapping) -> int: ...
    def record_recalibration(self, mechanism_id: str, subject: str, payload: Mapping) -> int: ...
    def record_event(self, mechanism_id: str, subject: str, payload: Mapping) -> int: ...
    def query(self, filters: AuditFilter = AuditFilter()) -> list[AuditRecord]: ...


class SQLiteAuditStore:
    def __init__(self, path: Path, *, clock: Callable[[], float] = time):
        self.path, self.clock = path, clock
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            version, = db.execute("PRAGMA user_version").fetchone()
            if version == SCHEMA_VERSION:
                return
            if version != 0:
                raise ValueError(f"Unsupported audit schema version {version}")
            for table in TABLES:
                db.execute(f"""CREATE TABLE {table} (
                    id INTEGER PRIMARY KEY, timestamp REAL NOT NULL, mechanism_id TEXT NOT NULL,
                    subject TEXT NOT NULL, payload TEXT NOT NULL)""")
                for operation in ("UPDATE", "DELETE"):
                    db.execute(f"""CREATE TRIGGER {table}_{operation.lower()} BEFORE {operation} ON {table}
                         BEGIN SELECT RAISE(ABORT, 'audit records are append-only'); END""")
                db.execute(f"""CREATE TRIGGER {table}_no_replace BEFORE INSERT ON {table}
                    WHEN EXISTS (SELECT 1 FROM {table} WHERE id = NEW.id)
                    BEGIN SELECT RAISE(ABORT, 'audit records are append-only'); END""")
            db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def _append(self, kind: Kind, mechanism_id: str, subject: str, payload: Mapping) -> int:
        if not mechanism_id or not subject:
            raise ValueError("mechanism_id and subject are required")
        timestamp = self.clock()
        if not math.isfinite(timestamp):
            raise ValueError("audit timestamp must be finite")
        values = timestamp, mechanism_id, subject, json.dumps(dict(payload), sort_keys=True, allow_nan=False)
        with closing(sqlite3.connect(self.path)) as db, db:
            cursor = db.execute(f"INSERT INTO {kind} (timestamp, mechanism_id, subject, payload) VALUES (?, ?, ?, ?)",
                                values)
            return cursor.lastrowid

    def record_verdict(self, mechanism_id: str, subject: str, payload: Mapping) -> int:
        return self._append("verdicts", mechanism_id, subject, payload)

    def record_recalibration(self, mechanism_id: str, subject: str, payload: Mapping) -> int:
        return self._append("recalibrations", mechanism_id, subject, payload)

    def record_event(self, mechanism_id: str, subject: str, payload: Mapping) -> int:
        return self._append("events", mechanism_id, subject, payload)

    def query(self, filters: AuditFilter = AuditFilter()) -> list[AuditRecord]:
        if filters.kind is not None and filters.kind not in TABLES:
            raise ValueError(f"Unknown audit record kind {filters.kind!r}")
        clauses, args = [], []
        for clause, value in (("kind = ?", filters.kind), ("mechanism_id = ?", filters.mechanism_id),
                              ("subject = ?", filters.subject), ("timestamp >= ?", filters.since),
                              ("timestamp < ?", filters.until)):
            if value is not None:
                clauses.append(clause)
                args.append(value)
        union = " UNION ALL ".join(
            f"SELECT '{table}' AS kind, id, timestamp, mechanism_id, subject, payload FROM {table}"
            for table in TABLES)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute(f"SELECT * FROM ({union}){where} ORDER BY timestamp, kind, id", args)
            return [AuditRecord(kind, id_, timestamp, mechanism, subject, json.loads(value))
                    for kind, id_, timestamp, mechanism, subject, value in rows]
