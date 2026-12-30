"""Several Gateways and one PostgreSQL, which is killed and frozen while they serve. The vLLM server is a mock."""
import asyncio
from collections import Counter
from contextlib import AsyncExitStack
from dataclasses import replace
import signal
import sys
from time import monotonic
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import aiohttp
from aiohttp import web
import pytest
from prometheus_client import CollectorRegistry

from gateway import shared
from gateway.app import GATEWAY, Gateway, create_app, load_config
from postgres import postgres  # noqa: F401
from test_gateway import CONFIG, serve, stream_bytes

USED = 10  # Tokens of one answer from stream_bytes.


def test_admission_treats_driver_protocol_failure_as_store_loss(monkeypatch):
    class DriverProtocolError(Exception):
        pass

    monkeypatch.setitem(sys.modules, "asyncpg", SimpleNamespace(
        PostgresError=OSError, InterfaceError=ConnectionError, InternalClientError=DriverProtocolError))
    loss = []
    store = shared.SharedLimits("unused", load_config(CONFIG), loss.append, CollectorRegistry())
    store.up = True
    store.used = {"a": 10}
    store.pool = SimpleNamespace(fetchrow=AsyncMock(side_effect=DriverProtocolError("closing connection")))
    lease = shared.Lease(uuid4(), "a", 1)

    with pytest.raises(TimeoutError):
        asyncio.run(store.admit(lease, 10))

    assert not store.up
    assert loss == [{"a": 10}]
    assert lease.id not in store.running


class Fleet:
    """`count` Gateways in front of one mock vLLM, whose answers wait while `gate` is closed."""

    def __init__(self, tmp_path, monkeypatch, url, count=2, **limits):
        monkeypatch.setenv("OPS_DATABASE_URL", url)
        self.tmp_path, self.count, self.limits = tmp_path, count, limits
        self.gate = asyncio.Event()
        self.gate.set()
        self.gateways, self.active, self.peak = [], 0, 0

    async def complete(self, request):
        await request.read()
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            await self.gate.wait()
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            for chunk in stream_bytes(False):
                await response.write(chunk)
            return response
        finally:
            self.active -= 1

    async def __aenter__(self):
        self.stack = await AsyncExitStack().__aenter__()
        upstream = web.Application()
        upstream.router.add_post("/v1/completions", self.complete)
        upstream = await self.stack.enter_async_context(serve(upstream))
        self.session = await self.stack.enter_async_context(aiohttp.ClientSession())
        self.urls = []
        for number in range(self.count):
            config = replace(load_config(CONFIG), upstream_url=upstream, log_path=self.tmp_path / f"{number}.jsonl",
                             gateways=self.count, **self.limits)
            app = create_app(config)
            self.gateways.append(app[GATEWAY])
            self.urls.append(await self.stack.enter_async_context(serve(app)))
        return self

    async def __aexit__(self, *error):
        self.gate.set()
        await self.stack.__aexit__(*error)

    async def ask(self, number=0, group="a", **body):
        async with self.session.post(self.urls[number % self.count] + "/v1/completions", headers={"X-Group": group},
                                     json={"prompt": "x", "max_tokens": 4, **body}) as response:
            text = await response.text()
            return response.status if response.status == 200 else (response.status, text)

    async def many(self, count, **options):
        return Counter(status if status == 200 else 429 for status in
                       await asyncio.gather(*(self.ask(number, **options) for number in range(count))))

    async def until(self, condition, seconds=10):
        end = monotonic() + seconds
        while not (result := await condition() if asyncio.iscoroutinefunction(condition) else condition()):
            assert monotonic() < end, "timed out"
            await asyncio.sleep(0.02)
        return result

    async def all_shared(self, up=True):
        await self.until(lambda: all(gateway.shared.up is up for gateway in self.gateways))

    async def query(self, sql):
        return await self.gateways[0].shared.pool.fetchval(sql)

    async def settled(self):
        await self.until(lambda: not any(gateway.shared.finished for gateway in self.gateways))


def test_two_gateways_admit_one_in_flight_limit_together(tmp_path, monkeypatch, postgres):  # noqa: F811
    async def exercise():
        async with Fleet(tmp_path, monkeypatch, postgres.url, group_limits={"a": 6}) as fleet:
            fleet.gate.clear()
            waiting = asyncio.create_task(fleet.many(40))
            await fleet.until(lambda: fleet.active == 6)
            await asyncio.sleep(0.3)
            assert fleet.active == 6
            fleet.gate.set()
            assert await waiting == {200: 6, 429: 34}
            await fleet.settled()
            assert await fleet.query("SELECT count(*) FROM gateway_running") == 0
    asyncio.run(exercise())


def test_one_client_at_the_limit_is_not_refused_between_its_own_requests(tmp_path, monkeypatch, postgres):  # noqa: F811
    async def exercise():
        async with Fleet(tmp_path, monkeypatch, postgres.url, group_limits={"a": 1}) as fleet:
            assert [await fleet.ask(number) for number in range(200)] == [200] * 200
    asyncio.run(exercise())


@pytest.mark.parametrize("limits, admitted", [
    ({"requests_per_minute": {"a": 10}}, range(10, 12)),   # 1 more if the test takes over 6 seconds
    ({"daily_token_budget": {"a": 100}}, range(10, 11)),
    ({"tokens_per_minute": {"a": 100}}, range(10, 13)),
])
def test_two_gateways_count_requests_and_tokens_together(tmp_path, monkeypatch, postgres, limits, admitted):  # noqa: F811
    async def exercise():
        async with Fleet(tmp_path, monkeypatch, postgres.url, **limits) as fleet:
            answers = []
            for number in range(24):
                answers.append(await fleet.ask(number))
                await fleet.settled()
            assert answers.count(200) in admitted
            assert all(status == 200 for status in answers[:10]), answers
            assert {answer[0] for answer in answers if answer != 200} == {429}
    asyncio.run(exercise())


def test_concurrent_requests_cannot_overshoot_a_daily_budget(tmp_path, monkeypatch, postgres):  # noqa: F811
    async def exercise():
        async with Fleet(tmp_path, monkeypatch, postgres.url, daily_token_budget={"a": 50}) as fleet:
            fleet.gate.clear()
            waiting = asyncio.create_task(fleet.many(60))
            await fleet.until(lambda: fleet.active == 10)  # Each holds 1 token of prompt and 4 of output.
            await asyncio.sleep(0.3)
            fleet.gate.set()
            assert await waiting == {200: 10, 429: 50}
            await fleet.settled()
            assert await fleet.query("SELECT used FROM gateway_tenants") == 10 * USED
    asyncio.run(exercise())


def test_the_store_dies_and_comes_back_while_requests_run(tmp_path, monkeypatch, postgres):  # noqa: F811
    async def exercise():
        async with Fleet(tmp_path, monkeypatch, postgres.url, group_limits={"a": 4}, daily_token_budget={"a": 10 ** 6}) as fleet:
            assert await fleet.many(4) == {200: 4}
            await fleet.settled()
            for gateway in fleet.gateways:  # Otherwise they know today's use as it was up to 5 seconds ago.
                await gateway.shared.beat()
            fleet.gate.clear()
            running = asyncio.create_task(fleet.many(2))
            await fleet.until(lambda: fleet.active == 2)
            # Admission acknowledges before WAL flush. Establish the durable state
            # this crash test expects to recover before simulating power loss.
            await fleet.query("CHECKPOINT")
            await asyncio.to_thread(postgres.kill)
            started = monotonic()
            waiting = asyncio.create_task(fleet.many(20))
            await fleet.until(lambda: fleet.active == 4)  # Each Gateway fills its half, and the running ones count.
            await fleet.all_shared(False)
            await asyncio.sleep(0.3)
            assert fleet.active == 4 and monotonic() - started < 3
            fleet.gate.set()
            assert (await running, await waiting) == ({200: 2}, {200: 2, 429: 18})
            for gateway in fleet.gateways:
                assert gateway.quotas.budgets["a"] <= (10 ** 6 - 4 * USED) // 2
            await asyncio.to_thread(postgres.start)
            await fleet.all_shared()
            await fleet.settled()
            assert await fleet.query("SELECT used FROM gateway_tenants") == 8 * USED  # Those of the outage too.
            assert await fleet.query("SELECT count(*) FROM gateway_running") == 0
            fleet.peak = 0
            fleet.gate.clear()
            waiting = asyncio.create_task(fleet.many(20))
            await fleet.until(lambda: fleet.active == 4)
            await asyncio.sleep(0.3)
            fleet.gate.set()
            assert await waiting == {200: 4, 429: 16} and fleet.peak == 4
    asyncio.run(exercise())


def test_a_frozen_store_delays_one_request_by_half_a_second_at_most(tmp_path, monkeypatch, postgres):  # noqa: F811
    async def exercise():
        async with Fleet(tmp_path, monkeypatch, postgres.url, group_limits={"a": 4}) as fleet:
            await fleet.all_shared()
            postgres.signal(signal.SIGSTOP)
            times = []
            for number in range(10):
                started = monotonic()
                assert await fleet.ask(number) == 200
                times.append(monotonic() - started)
            assert max(times) < shared.ADMIT_SECONDS + 0.4 and sorted(times)[7] < 0.2, times
            postgres.signal(signal.SIGCONT)
            await fleet.all_shared()
            await fleet.settled()
            assert await fleet.many(4) == {200: 4}
    asyncio.run(exercise())


def test_requests_of_a_dead_gateway_stop_counting(tmp_path, monkeypatch, postgres):  # noqa: F811
    async def exercise():
        async with Fleet(tmp_path, monkeypatch, postgres.url, group_limits={"a": 2}) as fleet:
            fleet.gate.clear()
            stuck = [asyncio.create_task(fleet.ask(0)) for _ in range(2)]
            await fleet.until(lambda: fleet.active == 2)
            assert (await fleet.ask(1))[0] == 429
            fleet.gateways[0].shared.task.cancel()  # No more beats, as after a crash.
            await fleet.query("UPDATE gateway_alive SET seen = seen - interval '16 seconds' "
                              f"WHERE gateway = '{fleet.gateways[0].shared.name}'")
            waiting = asyncio.create_task(fleet.ask(1))
            await fleet.until(lambda: fleet.active == 3)
            fleet.gate.set()
            assert await waiting == 200 and await asyncio.gather(*stuck) == [200, 200]
            fleet.gateways[0].shared.finished.clear()
    asyncio.run(exercise())


def test_an_admission_nobody_waited_for_is_cleaned_up(tmp_path, monkeypatch, postgres):  # noqa: F811
    async def exercise():
        async with Fleet(tmp_path, monkeypatch, postgres.url, group_limits={"a": 1}) as fleet:
            name = fleet.gateways[0].shared.name
            await fleet.query("INSERT INTO gateway_running VALUES (gen_random_uuid(), "
                              f"'{name}', 'a', 1, 5, now() - interval '31 seconds')")
            assert (await fleet.ask())[0] == 429
            await fleet.gateways[0].shared.beat()
            assert await fleet.ask() == 200
    asyncio.run(exercise())


def test_gateways_start_and_serve_without_the_store(tmp_path, monkeypatch, postgres):  # noqa: F811
    postgres.kill()

    async def exercise():
        async with Fleet(tmp_path, monkeypatch, postgres.url, group_limits={"a": 2}) as fleet:
            assert await fleet.many(2) == {200: 2}
            await asyncio.to_thread(postgres.start)
            await fleet.all_shared()
            await fleet.settled()
            async with fleet.session.get(fleet.urls[0] + "/metrics") as response:
                assert "gateway_shared_limits_up 1.0" in await response.text()
    asyncio.run(exercise())


def test_a_restored_database_without_our_tables_is_set_up_again(tmp_path, monkeypatch, postgres):  # noqa: F811
    async def exercise():
        async with Fleet(tmp_path, monkeypatch, postgres.url, group_limits={"a": 2}) as fleet:
            tables = "gateway_alive, gateway_running, gateway_tenants"
            await fleet.gateways[0].shared.pool.execute(f"LOCK {tables}; DROP TABLE {tables}")
            assert await fleet.many(2) == {200: 2}
            await fleet.until(lambda: all(gateway.shared.up and gateway.shared.pool for gateway in fleet.gateways))
            assert await fleet.many(2) == {200: 2}
    asyncio.run(exercise())


def test_a_client_cannot_push_the_store_offline_with_huge_numbers(tmp_path, monkeypatch, postgres):  # noqa: F811
    async def exercise():
        async with Fleet(tmp_path, monkeypatch, postgres.url, tokens_per_minute={"a": 100}) as fleet:
            await fleet.ask(n=2 ** 31 - 1, prompt=["x"] * 50, max_tokens=2 ** 31 - 1)
            assert all(gateway.shared.up for gateway in fleet.gateways)
    asyncio.run(exercise())


def test_a_tenant_without_limits_never_waits_for_the_store(tmp_path, monkeypatch, postgres):  # noqa: F811
    async def exercise():
        async with Fleet(tmp_path, monkeypatch, postgres.url, group_limits={"a": 1}) as fleet:
            async def never(*_):
                raise AssertionError
            for gateway in fleet.gateways:
                gateway.shared.admit = never
            assert await fleet.many(5, group="free") == {200: 5}
    asyncio.run(exercise())


def test_shares_never_exceed_the_limits():
    assert shared.share({"a": 7, "b": 1, "c": 0}, 2) == {"a": 3, "b": 1, "c": 0}


def test_settings(monkeypatch):
    assert shared.parse_shared(None) is None and shared.parse_shared({"gateways": 2}) == 2
    for wrong in ({}, {"gateways": 0}, {"gateways": True}, {"gateways": 2, "x": 1}, 2):
        with pytest.raises(ValueError):
            shared.parse_shared(wrong)
    monkeypatch.delenv("OPS_DATABASE_URL", raising=False)
    with pytest.raises(ValueError, match="OPS_DATABASE_URL"):
        Gateway(replace(load_config(CONFIG), gateways=2))
