"""Sign-ins that several Consoles share, in PostgreSQL. See docs/high_availability.md.

Without the database nobody is signed in: a session that was ended on one Console must not go on working on another.
API keys still work.
"""
from contextlib import asynccontextmanager
from hashlib import sha256
import json
from secrets import token_bytes
from time import monotonic

from audit.database import DatabaseAway

WAIT_SECONDS = 3
SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (id bytea PRIMARY KEY, owner bytea NOT NULL, opened timestamptz NOT NULL DEFAULT clock_timestamp(),
  expires timestamptz NOT NULL, data text NOT NULL);
CREATE TABLE IF NOT EXISTS sso_used (state bytea PRIMARY KEY, expires timestamptz NOT NULL);
CREATE TABLE IF NOT EXISTS sso_key (only_one bool PRIMARY KEY DEFAULT true CHECK (only_one), key bytea NOT NULL);
"""


def hidden(value):
    """What is stored of a cookie, so that a copy of the database signs nobody in."""
    return sha256(value.encode()).digest()


class SharedSessions:
    def __init__(self, url):
        import asyncpg  # Only a deployment with several Consoles needs the package.
        self.asyncpg, self.url, self.pool = asyncpg, url, None
        self.errors = (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError)

    @asynccontextmanager
    async def transaction(self):
        try:
            if self.pool is None:
                pool = await self.asyncpg.create_pool(self.url, min_size=0, max_size=4, timeout=WAIT_SECONDS, command_timeout=WAIT_SECONDS)
                async with pool.acquire(timeout=WAIT_SECONDS) as database, database.transaction():
                    await database.execute("SELECT pg_advisory_xact_lock(7303)")  # Two Consoles may start at once.
                    await database.execute(SCHEMA)
                if self.pool is None:
                    self.pool = pool
                else:
                    pool.terminate()
            async with self.pool.acquire(timeout=WAIT_SECONDS) as database, database.transaction():
                yield database
        except self.errors as error:
            raise DatabaseAway(type(error).__name__) from error

    async def close(self):
        if self.pool:
            self.pool.terminate()

    async def add(self, sid, owner, seconds, data, most):
        async with self.transaction() as database:
            await database.execute("SELECT pg_advisory_xact_lock(7304)")
            await database.execute("DELETE FROM sessions WHERE expires <= now()")
            if await database.fetchval("SELECT count(*) FROM sessions") >= most:
                await database.execute("""DELETE FROM sessions WHERE id = (SELECT id FROM sessions WHERE owner =
                    (SELECT owner FROM sessions GROUP BY owner ORDER BY count(*) DESC, min(opened) LIMIT 1) ORDER BY opened LIMIT 1)""")
            await database.execute("INSERT INTO sessions (id, owner, expires, data) VALUES ($1, $2, now() + $3 * interval '1 second', $4)",
                                   hidden(sid), owner, float(seconds), json.dumps(data))

    async def find(self, sid):
        """Return (data, when it ends by this process's monotonic clock), or None."""
        async with self.transaction() as database:
            row = await database.fetchrow("""SELECT data, extract(epoch FROM expires - now())::float8 AS seconds FROM sessions
                WHERE id = $1 AND expires > now()""", hidden(sid))
        return (json.loads(row["data"]), monotonic() + row["seconds"]) if row else None

    async def remove(self, sid):
        async with self.transaction() as database:
            await database.execute("DELETE FROM sessions WHERE id = $1", hidden(sid))

    async def sso_key(self):
        """The secret behind every single sign-on, so that one Console can finish what another one started."""
        async with self.transaction() as database:
            await database.execute("INSERT INTO sso_key (key) VALUES ($1) ON CONFLICT DO NOTHING", token_bytes(32))
            return await database.fetchval("SELECT key FROM sso_key")

    async def use(self, state, seconds):
        """False when a Console has already accepted this sign-in."""
        async with self.transaction() as database:
            await database.execute("DELETE FROM sso_used WHERE expires <= now()")
            return bool(await database.fetchval("""INSERT INTO sso_used VALUES ($1, now() + $2 * interval '1 second')
                ON CONFLICT DO NOTHING RETURNING true""", hidden(state), float(seconds)))
