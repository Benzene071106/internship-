"""Keep incidents in SQLite, so that a restart does not forget what is open."""
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
import sys
import time

from prometheus_client import Counter


class IncidentStore:
    """A failing disk must not stop alerts, so every error is counted and logged, never raised."""

    def __init__(self, path, registry):
        self.path, self.unsaved = Path(path), {}
        self.failures = Counter("incident_store_failures_total", "Failed reads or writes of the incident store",
                                registry=registry)

    def failed(self, action, error):
        self.failures.inc()
        print(f"notify: incident store {action} failed ({type(error).__name__})", file=sys.stderr, flush=True)

    @contextmanager
    def connect(self):
        """One transaction. The file is closed even if it turns out not to be a database, so it can be renamed."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=1)) as database, database:
            database.execute("CREATE TABLE IF NOT EXISTS incidents "
                             "(id TEXT PRIMARY KEY, status TEXT NOT NULL, opened_at REAL NOT NULL, data TEXT NOT NULL)")
            yield database

    def load(self):
        """Return the stored rows, oldest first. An unreadable file is moved aside, not deleted."""
        if not self.path.exists():
            return []
        try:
            with self.connect() as database:
                return [json.loads(data) for data, in database.execute("SELECT data FROM incidents ORDER BY opened_at, rowid")]
        except (sqlite3.DatabaseError, ValueError, OSError) as error:
            self.failed("read", error)
            try:
                self.path.replace(self.path.with_name(f"{self.path.name}.unreadable-{int(time.time())}"))
            except OSError as problem:
                self.failed("move", problem)
            return []

    def delete(self, before, keep):
        """Delete incidents that were resolved before this time, except the IDs in keep."""
        try:
            with self.connect() as database:
                old = [(key,) for key, data in database.execute("SELECT id, data FROM incidents WHERE status = 'resolved'")
                       if key not in keep and (json.loads(data).get("resolved_at") or before) < before]
                database.executemany("DELETE FROM incidents WHERE id = ?", old)
        except (sqlite3.Error, ValueError, OSError) as error:
            self.failed("delete", error)

    def save(self, rows):
        """Write rows in one transaction. Rows that could not be written are tried again with the next change."""
        self.unsaved.update((row["id"], row) for row in rows)
        if not self.unsaved:
            return
        try:
            with self.connect() as database:
                database.executemany("INSERT OR REPLACE INTO incidents VALUES (?, ?, ?, ?)", [
                    (row["id"], row["status"], row["opened_at"], json.dumps(row)) for row in self.unsaved.values()])
            self.unsaved.clear()
        except (sqlite3.Error, OSError) as error:
            self.failed("write", error)
