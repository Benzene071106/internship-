"""Keep incidents in PostgreSQL, and let one of several notifiers act on them. See docs/high_availability.md.

The active notifier holds a lock in the database for as long as its connection lives. The others wait for that lock, so one
of them takes over when the connection dies. A page sent twice is better than none: a notifier that lost the database goes on
from memory, and one that starts and finds no database for ALONE_SECONDS works alone.
"""
import asyncio
import json
import sys
from time import monotonic

from prometheus_client import Counter, Gauge

LOCK = 7302
CHECK_SECONDS = 1
WAIT_SECONDS = 5     # After an outage of the database, whoever was active gets the lock back first.
ALONE_SECONDS = 30
SETTINGS = {"tcp_keepalives_idle": "5", "tcp_keepalives_interval": "5", "tcp_keepalives_count": "2",
            "statement_timeout": "5000"}  # A node that lost power never closes its connection.
SCHEMA = """CREATE TABLE IF NOT EXISTS incidents
  (id text PRIMARY KEY, status text NOT NULL, opened_at float8 NOT NULL, data text NOT NULL)"""


class Replaced(Exception):
    """Another notifier is active."""


class SharedIncidentStore:
    def __init__(self, url, registry):
        import asyncpg  # Only a deployment with several notifiers needs the package.
        self.asyncpg, self.url = asyncpg, url
        self.errors = (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError)
        self.active, self.unsaved, self.old, self.wake = False, {}, {}, asyncio.Event()
        self.connected, self.written = False, asyncio.Event()
        self.failures = Counter("incident_store_failures_total", "Failed reads or writes of the incident store", registry=registry)
        Gauge("incident_notifier_active", "1 for the notifier that sends messages, 0 for one that waits to take over",
              registry=registry).set_function(lambda: float(self.active))

    def failed(self, action, error):
        self.failures.inc()
        print(f"notify: incident store {action} failed ({type(error).__name__})", file=sys.stderr, flush=True)

    def load(self):
        return []  # The rows come with the lock, in run().

    def save(self, rows):
        self.unsaved.update((row["id"], row) for row in rows)
        self.written.clear()
        self.wake.set()

    async def flush(self, seconds=2):
        """Wait until the database has every row, so that Alertmanager hears "accepted" only for what survives a crash.
        Without a database there is nothing to wait for."""
        if self.connected and self.unsaved:
            try:
                await asyncio.wait_for(self.written.wait(), seconds)
            except asyncio.TimeoutError:
                pass

    def delete(self, before, keep):
        self.old = {"before": before, "keep": list(keep)}
        self.wake.set()

    async def write(self, database):
        self.wake.clear()
        rows, old = dict(self.unsaved), self.old
        async with database.transaction():
            await database.executemany("""INSERT INTO incidents VALUES ($1, $2, $3, $4) ON CONFLICT (id) DO UPDATE
                SET status = EXCLUDED.status, opened_at = EXCLUDED.opened_at, data = EXCLUDED.data""",
                [(row["id"], row["status"], row["opened_at"], json.dumps(row)) for row in rows.values()])
            if old:
                await database.execute("""DELETE FROM incidents WHERE status = 'resolved' AND id <> ALL ($2)
                    AND (data::json->>'resolved_at')::float8 < $1""", old["before"], old["keep"])
        self.unsaved = {key: row for key, row in self.unsaved.items() if rows.get(key) is not row}
        if self.old is old:
            self.old = {}
        if not self.unsaved:
            self.written.set()

    async def run(self, activate):
        """Wait for the lock, call activate with the stored rows, and then write changes. Raise Replaced when another took over."""
        began = monotonic()
        while True:
            database = None
            try:
                database = await self.asyncpg.connect(self.url, timeout=5, command_timeout=5, server_settings=SETTINGS)
                if not self.active:
                    await asyncio.sleep(WAIT_SECONDS)
                while not await database.fetchval("SELECT pg_try_advisory_lock($1)", LOCK):
                    if self.active:
                        raise Replaced
                    began = monotonic()
                    await asyncio.sleep(CHECK_SECONDS)
                await database.execute(SCHEMA)
                rows = await database.fetch("SELECT data FROM incidents ORDER BY opened_at, id")
                activate([json.loads(row["data"]) for row in rows])
                self.active = self.connected = True
                while True:
                    await self.write(database)
                    try:
                        await asyncio.wait_for(self.wake.wait(), CHECK_SECONDS)
                    except TimeoutError:
                        await database.fetchval("SELECT 1")  # Notice a lost connection, and with it the lock.
            except self.errors as error:
                if self.active or database:
                    self.failed("connection", error)
                if not self.active and monotonic() - began > ALONE_SECONDS:
                    print("notify: no database, working alone", file=sys.stderr, flush=True)
                    self.active = True
                await asyncio.sleep(CHECK_SECONDS)
            finally:
                self.connected = False
                if database:
                    database.terminate()
