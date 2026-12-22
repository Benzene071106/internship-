"""Keep incidents in SQLite, so that a restart does not forget what is open."""
from contextlib import closing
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

    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        database = sqlite3.connect(self.path, timeout=1)
        database.execute("CREATE TABLE IF NOT EXISTS incidents "
                         "(id TEXT PRIMARY KEY, status TEXT NOT NULL, opened_at REAL NOT NULL, data TEXT NOT NULL)")
        return database

    def load(self):
        """Return the stored rows, oldest first. An unreadable file is moved aside, not deleted."""
        if not self.path.exists():
            return []
        try:
            with closing(self.connect()) as database:
                return [json.loads(data) for data, in database.execute("SELECT data FROM incidents ORDER BY opened_at, rowid")]
        except (sqlite3.DatabaseError, ValueError, OSError) as error:
            self.failed("read", error)
            try:
                self.path.replace(self.path.with_name(f"{self.path.name}.unreadable-{int(time.time())}"))
            except OSError as problem:
                self.failed("move", problem)
            return []

    def save(self, rows):
        """Write rows in one transaction. Rows that could not be written are tried again with the next change."""
        self.unsaved.update((row["id"], row) for row in rows)
        if not self.unsaved:
            return
        try:
            with closing(self.connect()) as database, database:
                database.executemany("INSERT OR REPLACE INTO incidents VALUES (?, ?, ?, ?)", [
                    (row["id"], row["status"], row["opened_at"], json.dumps(row)) for row in self.unsaved.values()])
            self.unsaved.clear()
        except (sqlite3.Error, OSError) as error:
            self.failed("write", error)
