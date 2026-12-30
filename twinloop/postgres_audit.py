"""The append-only history of twinloop.audit in PostgreSQL, for several Consoles. Call it from a thread, not from an event loop."""
import asyncio
import json

from audit.database import DatabaseAway
from twinloop.audit import AuditFilter, AuditRecord, SQLiteAuditStore, TABLES

WAIT_SECONDS = 5
SCHEMA = """
CREATE OR REPLACE FUNCTION history_is_append_only() RETURNS trigger LANGUAGE plpgsql AS
  $$ BEGIN RAISE EXCEPTION 'audit records are append-only'; END $$;
""" + "".join(f"""
CREATE TABLE IF NOT EXISTS {table} (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, timestamp float8 NOT NULL,
  mechanism_id text NOT NULL, subject text NOT NULL, payload text NOT NULL);
CREATE OR REPLACE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON {table}
  FOR EACH STATEMENT EXECUTE FUNCTION history_is_append_only();
""" for table in TABLES)


class PostgresAuditStore(SQLiteAuditStore):
    ready = set()  # Databases whose tables this process has checked.

    def __init__(self, url):
        self.url = url

    def run(self, work):
        return asyncio.run(self.connected(work))

    async def connected(self, work):
        import asyncpg
        try:
            database = await asyncpg.connect(self.url, timeout=WAIT_SECONDS, command_timeout=WAIT_SECONDS)
            try:
                async with database.transaction():
                    if self.url not in self.ready:
                        await database.execute("SELECT pg_advisory_xact_lock(7305)")
                        await database.execute(SCHEMA)
                    result = await work(database)
                self.ready.add(self.url)
                return result
            finally:
                database.terminate()
        except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError) as error:
            raise DatabaseAway(type(error).__name__) from error

    def _append(self, kind, mechanism_id, subject, payload):
        if not mechanism_id or not subject:
            raise ValueError("mechanism_id and subject are required")
        text = json.dumps(dict(payload), sort_keys=True, allow_nan=False)

        async def insert(database):
            # One at a time and by the database's clock, so that the order is the same for every Console.
            await database.execute(f"LOCK TABLE {kind} IN SHARE ROW EXCLUSIVE MODE")
            return await database.fetchval(f"""INSERT INTO {kind} (timestamp, mechanism_id, subject, payload)
                VALUES (extract(epoch FROM clock_timestamp()), $1, $2, $3) RETURNING id""", mechanism_id, subject, text)
        return self.run(insert)

    def query(self, filters=AuditFilter()):
        if filters.kind is not None and filters.kind not in TABLES:
            raise ValueError(f"Unknown audit record kind {filters.kind!r}")
        union = " UNION ALL ".join(f"SELECT '{table}' AS kind, * FROM {table}" for table in TABLES)

        async def select(database):
            return await database.fetch(f"""SELECT * FROM ({union}) AS history
                WHERE ($1::text IS NULL OR kind = $1) AND ($2::text IS NULL OR mechanism_id = $2)
                  AND ($3::text IS NULL OR subject = $3) AND ($4::float8 IS NULL OR timestamp >= $4)
                  AND ($5::float8 IS NULL OR timestamp < $5) ORDER BY timestamp, kind, id""",
                filters.kind, filters.mechanism_id, filters.subject, filters.since, filters.until)
        return [AuditRecord(row["kind"], row["id"], row["timestamp"], row["mechanism_id"], row["subject"], json.loads(row["payload"]))
                for row in self.run(select)]
