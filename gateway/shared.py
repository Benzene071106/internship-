"""Count team limits together with the other Gateways, in PostgreSQL. See docs/high_availability.md.

The store must never stop inference. If it does not answer, this Gateway goes on alone with an equal share of every limit,
so all Gateways together stay within the limits (a share is at least 1). It tries the store again every few seconds.
"""
import asyncio
from contextlib import suppress
from dataclasses import dataclass
import logging
from pathlib import Path
import socket
from time import time
from uuid import UUID, uuid4

from prometheus_client import Gauge

from .quota import day

ADMIT_SECONDS = 0.5   # A request waits at most this long for the store.
BEAT_SECONDS = 5      # The store forgets a Gateway after three missed beats.
CLOSE_SECONDS = 5
RECHECK_SECONDS = 0.05


def parse_shared(data):
    """The number of Gateways, or None when the setting is absent."""
    if data is None:
        return None
    if not isinstance(data, dict) or set(data) != {"gateways"} or type(data["gateways"]) is not int or data["gateways"] < 1:
        raise ValueError("shared_limits takes gateways, the number of Gateways that share the limits")
    return data["gateways"]


def share(limits, gateways):
    return {tenant: max(1, limit // gateways) if limit else 0 for tenant, limit in limits.items()}


@dataclass
class Lease:
    id: UUID
    tenant: str
    parallel: int
    outage: bool = False  # Admitted by this Gateway alone.


class SharedLimits:
    def __init__(self, url, config, on_loss, registry):
        import asyncpg  # Only a deployment with several Gateways needs the package.
        self.asyncpg, self.url, self.on_loss = asyncpg, url, on_loss
        self.errors = (asyncpg.PostgresError, asyncpg.InterfaceError, asyncpg.InternalClientError,
                       OSError, TimeoutError)
        self.limits = (config.daily_token_budget, config.group_limits, config.tokens_per_minute, config.requests_per_minute)
        self.name = f"{socket.gethostname()}-{uuid4().hex[:8]}"  # New at every start: old requests died with the old process.
        self.up, self.pool, self.used = False, None, {}
        self.running, self.finished, self.wake = {}, [], asyncio.Event()
        Gauge("gateway_shared_limits_up", "0 while this Gateway enforces its own share of the limits, because the store does not answer",
              registry=registry).set_function(lambda: float(self.up))

    def covers(self, tenant):
        return any(tenant in limits for limits in self.limits)

    async def open(self):
        with suppress(*self.errors):
            await self.beat()
        self.task = asyncio.create_task(self.work())

    async def connect(self):
        # Use the original asynchronous WAL commit behavior for shared limit accounting.
        # Acquire on demand; the initial schema transaction below verifies the connection.
        # A zero floor prevents background pool refill racing with a database shutdown.
        pool = await self.asyncpg.create_pool(self.url, min_size=0, max_size=8, timeout=ADMIT_SECONDS * 4,
                                              command_timeout=BEAT_SECONDS,
                                              server_settings={"synchronous_commit": "off"})
        try:
            async with pool.acquire() as connection, connection.transaction():
                await connection.execute("SELECT pg_advisory_xact_lock(7301)")  # Two Gateways may start at once.
                await connection.execute(Path(__file__).with_name("shared.sql").read_text(encoding="utf-8"))
        except BaseException:
            pool.terminate()
            raise
        self.pool = pool

    async def beat(self):
        if self.pool is None:
            await self.connect()
        waiting = [lease for lease, _, _ in self.finished]
        outage = [lease for lease in self.running.values() if lease.outage]
        rows = await self.pool.fetch("SELECT * FROM gateway_beat($1, $2, $3, $4, $5)", self.name,
                                     [*self.running, *(lease.id for lease in waiting)], [lease.id for lease in outage],
                                     [lease.tenant for lease in outage], [lease.parallel for lease in outage])
        self.used = dict(rows)
        if not self.up:
            logging.getLogger(__name__).warning("Shared limits: the store answers, limits are counted together")
        self.up = True

    def lost(self, error):
        if self.up:
            logging.getLogger(__name__).error("Shared limits: the store does not answer (%s), using this Gateway's share",
                                              type(error).__name__)
            self.up = False
            self.on_loss(self.used)

    async def work(self):
        while True:
            try:
                await self.beat()
                await self.flush()
                clock = asyncio.get_running_loop().time
                deadline = clock() + BEAT_SECONDS
                while (remaining := deadline - clock()) > 0:
                    try:
                        await asyncio.wait_for(self.wake.wait(), remaining)
                    except TimeoutError:
                        break  # Time for the next beat.
                    await self.flush()
            except self.errors as error:
                self.lost(error)
                if self.pool:  # Connect again from the start: the next answer may come from a restored database.
                    self.pool.terminate()
                    self.pool = None
                await asyncio.sleep(1)

    async def flush(self):
        self.wake.clear()
        batch = sorted(self.finished, key=lambda item: item[0].tenant)  # One order of row locks in every Gateway.
        if batch:
            # This runs after inference. Keep completed counts durable on the primary
            # before dropping the batch, without waiting for any replication connection.
            async with self.pool.acquire() as connection, connection.transaction():
                await connection.execute("SET LOCAL synchronous_commit = local")
                await connection.executemany("SELECT gateway_finish($1, $2, $3, $4, $5)", [
                    (lease.id, lease.tenant, used, date, lease.outage) for lease, used, date in batch])
            del self.finished[:len(batch)]

    async def answer(self, query):
        """asyncio.timeout would wait until the store confirms that it stopped, and a frozen store never does."""
        task = asyncio.ensure_future(query)
        try:
            await asyncio.wait({task}, timeout=ADMIT_SECONDS)
            if task.done():
                return task.result()
            raise TimeoutError
        finally:
            if not task.done():
                task.cancel()
                task.add_done_callback(lambda task: task.cancelled() or task.exception())

    async def admit(self, lease, charge):
        """Return (refusal or None, seconds to wait). Raise TimeoutError when the store does not answer."""
        limits = [limits.get(lease.tenant) for limits in self.limits]
        sizes = min(lease.parallel, 2 ** 31 - 1), min(charge, 2 ** 53)  # A client chooses these. They must fit the columns.
        self.running[lease.id] = lease  # Before the answer, so that no beat takes the new row for a lost one.
        refusal, pool = "none yet", self.pool  # A failed beat sets self.pool to None at any await.
        try:
            if pool is None:
                raise TimeoutError
            for last in (False, True):
                refusal, wait = await self.answer(pool.fetchrow(
                    "SELECT refusal, wait FROM gateway_admit($1, $2, $3, $4, $5, $6, $7, $8, $9)",
                    lease.id, self.name, lease.tenant, *sizes, *limits))
                if refusal != "inflight" or last:
                    return refusal, wait
                await asyncio.sleep(RECHECK_SECONDS)  # The end of the client's previous request may still be on its way.
        except self.errors as error:
            self.lost(error)
            raise TimeoutError from None
        finally:
            if refusal:  # Also when the client has gone. A row that was written after all goes with a later beat.
                self.running.pop(lease.id, None)

    def alone(self, lease):
        """This Gateway admitted a request without the store, which hears about it later."""
        lease.outage = True
        self.running[lease.id] = lease

    def finish(self, lease, started, used):
        """Report later what the request used. The client does not wait for this."""
        self.running.pop(lease.id, None)
        self.finished.append((lease, used, day(started)))
        self.wake.set()

    async def close(self):
        self.task.cancel()
        with suppress(asyncio.CancelledError):
            await self.task
        with suppress(*self.errors):
            async with asyncio.timeout(CLOSE_SECONDS):
                if self.pool:
                    await self.flush()
                    await self.pool.execute("DELETE FROM gateway_alive WHERE gateway = $1", self.name)
                    await self.pool.close()
        if self.finished:
            logging.getLogger(__name__).error("Shared limits: %d finished requests were not counted", len(self.finished))
