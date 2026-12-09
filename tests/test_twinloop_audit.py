from contextlib import closing
import sqlite3

import pytest

from twinloop.audit import AuditFilter, AuditStore, SQLiteAuditStore


def test_records_and_filters_survive_reopen(tmp_path):
    path = tmp_path / "audit.sqlite"
    store: AuditStore = SQLiteAuditStore(path, clock=iter([10, 20, 30, 40]).__next__)
    assert store.record_verdict("old", "gate-1", {"verdict": "DENY"}) == 1
    store.record_event("old", "drift", {"threshold": 0.3})
    store.record_recalibration("old", "candidate", {"decision": "rejected"})
    assert store.record_verdict("new", "gate-2", {"verdict": "ALLOW"}) == 2
    reopened = SQLiteAuditStore(path)
    assert [record.kind for record in reopened.query()] == ["verdicts", "events", "recalibrations", "verdicts"]
    [verdict] = reopened.query(AuditFilter(kind="verdicts", mechanism_id="old", subject="gate-1"))
    assert verdict.payload == {"verdict": "DENY"} and verdict.timestamp == 10
    assert [r.timestamp for r in reopened.query(AuditFilter(since=20, until=40))] == [20, 30]
    assert reopened.query(AuditFilter(subject="' OR 1=1 --")) == []


@pytest.mark.parametrize("statement", [
    "UPDATE events SET subject = 'overwrite'",
    "DELETE FROM events",
    "INSERT OR REPLACE INTO events VALUES (1, 10, 'new', 'replacement', '{}')",
])
def test_audit_schema_is_versioned_and_append_only(tmp_path, statement):
    path = tmp_path / "audit.sqlite"
    store = SQLiteAuditStore(path, clock=lambda: 0)
    store.record_event("old", "start", {})
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute(statement)
    assert store.query()[0].subject == "start"


def test_rejects_future_schema_and_non_json_data(tmp_path):
    path = tmp_path / "audit.sqlite"
    store = SQLiteAuditStore(path)
    with pytest.raises(ValueError):
        store.record_verdict("old", "gate", {"value": float("nan")})
    assert store.query() == []
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA user_version = 99")
    with pytest.raises(ValueError, match="99"):
        SQLiteAuditStore(path)
