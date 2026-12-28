import asyncio
from dataclasses import replace
import json

import aiohttp
from prometheus_client import Gauge
from aiohttp import web
import pytest

from gateway.app import create_app, load_config
from gateway.fair_queue import FairQueue, SlotQueue, Turnstile, parse_fair_queue, prompt_tokens
from enginesim import quantile
from scripts.fair_queue_sim import BURSTS, QUIET, SERVER, dispatch
from tests.test_gateway import CONFIG, serve, stream_bytes
from twinloop import policy_sim
from twinloop.f3_incident import CONSTANTS


def order(queue, prompt=10):
    out = []
    while sent := queue.ready():
        out += sent
        for _ in sent:
            queue.done(prompt)
    return out


def test_a_burst_does_not_go_ahead_of_the_quiet_tenant():
    queue = FairQueue(10)
    queue.add("burst", 10, 10, "b0")
    assert queue.ready() == ["b0"]
    for i in range(1, 6):
        queue.add("burst", 10, 10, f"b{i}")
    queue.add("quiet", 10, 10, "q0")
    queue.done(10)
    assert order(queue)[:2] in (["q0", "b1"], ["b1", "q0"])


def test_weights_split_service_and_long_answers_count():
    queue = FairQueue(1, {"a": 3})
    for i in range(12):
        queue.add("a", 1, 9, "a")
        queue.add("b", 1, 9, "b")
    assert order(queue, 1)[:8].count("a") == 6
    queue = FairQueue(1)
    for i in range(12):
        queue.add("short", 1, 9, "s")
        queue.add("long", 1, 99, "l")
    assert order(queue, 1)[:11].count("l") <= 2


def test_large_request_runs_alone_and_an_idle_queue_forgets():
    queue = FairQueue(10)
    queue.add("a", 500, 1, "big")
    queue.add("b", 1, 1, "small")
    assert queue.ready() == ["big"] and queue.ready() == []
    queue.done(500)
    assert queue.ready() == ["small"]
    queue.done(1)
    queue.ready()
    assert (queue.pending, queue.last, queue.lines) == (0, {}, {})


@pytest.mark.parametrize("bad", [[], {}, {"max_pending_tokens": 0}, {"max_pending_tokens": True}, {"max_pending_tokens": 5, "x": 1}, {"max_pending_tokens": 5, "slots": 7}, {"max_pending_tokens": 5, "slots": True},
                                 {"max_pending_tokens": 5, "weights": {"a": 0}}, {"max_pending_tokens": 5, "weights": {"a": float("nan")}}])
def test_bad_settings_are_refused(bad):
    with pytest.raises(ValueError):
        parse_fair_queue(bad)


def test_off_by_default_and_prompt_sizes():
    assert load_config(CONFIG).fair_queue is None
    assert prompt_tokens({"prompt": [1, 2, 3]}) == 3 and prompt_tokens({"prompt": [[1, 2], [3]]}) == 3
    assert prompt_tokens({"prompt": "x" * 400}) == 100 and prompt_tokens({}) == 1


def test_with_slots_one_team_never_fills_the_server():
    queue = SlotQueue(10_000, {}, 80)
    for i in range(200):
        queue.add("burst", 1, 600, ("burst", i))
    assert len(queue.ready()) == 70  # The next one would need 71 <= 7 * (80 - 71).
    for _ in range(70):
        queue.done(1)  # First tokens: the old queue would now send 130 more.
    assert queue.ready() == []
    queue.add("quiet", 1, 1, "quiet")
    assert queue.ready() == ["quiet"], "passes the waiting burst"
    queue.finish("quiet")
    for _ in range(3):
        queue.finish("burst")
    assert [item[0] for item in queue.ready()] == ["burst"] * 3


def test_slots_count_parallel_completions_and_a_large_request_still_runs():
    queue = SlotQueue(10_000, {}, 80)
    queue.add("a", 1, 1, "sixty", 60)
    queue.add("a", 1, 1, "more", 20)
    queue.add("b", 1, 1, "larger than the server", 200)
    assert queue.ready() == ["sixty", "larger than the server"]
    queue.finish("b", 200)
    queue.finish("a", 60)
    assert queue.ready() == ["more"]
    queue.done(3)
    queue.finish("a", 20)
    assert queue.ready() == [] and not queue.running and not queue.size and not queue.last


def test_a_slot_is_free_only_when_the_answer_ends():
    async def run():
        gate = Turnstile(1000, {}, lambda team: Gauge("x", "x", registry=None), 8)
        first = [await gate.enter("a", 1, 1, 1) for _ in range(7)]
        waiting = asyncio.create_task(gate.enter("a", 1, 1, 5))
        for leave in first:
            leave()
        await asyncio.sleep(0)
        assert not waiting.done()
        first[0](ended=True)
        first[0](ended=True)
        assert (await waiting) and gate.queue.running == {"a": 7}
        with pytest.raises(TimeoutError):
            await gate.enter("a", 1, 1, 0.01)
        assert gate.queue.running == {"a": 7} and len(gate.queue.size) == 0
    asyncio.run(run())


def test_the_gateway_frees_a_slot_when_an_answer_ends_not_at_its_first_token(tmp_path):
    async def run():
        begun, end = asyncio.Queue(), asyncio.Event()

        async def complete(request):
            body = await request.json()
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            await response.write(b'data: {"choices":[{"index":0,"text":"a","finish_reason":null}]}\n\n')
            begun.put_nowait(body["model"])
            await end.wait()
            await response.write(b"data: [DONE]\n\n")
            return response
        app = web.Application()
        app.router.add_post("/v1/completions", complete)
        async with serve(app) as upstream:
            config = replace(load_config(CONFIG), upstream_url=upstream, log_path=tmp_path / "log", fair_queue=(10_000, {}, 16))
            async with serve(create_app(config)) as url, aiohttp.ClientSession() as client:
                async def send(team):
                    body = {"model": team, "prompt": "x", "max_tokens": 5}
                    async with client.post(url + "/v1/completions", json=body, headers={"X-Group": team}) as reply:
                        return reply.status
                burst = [asyncio.create_task(send("burst")) for _ in range(20)]
                for _ in range(14):
                    assert await asyncio.wait_for(begun.get(), 3) == "burst"
                quiet = asyncio.create_task(send("quiet"))
                assert await asyncio.wait_for(begun.get(), 3) == "quiet" and begun.empty()
                end.set()
                assert await asyncio.gather(quiet, *burst) == [200] * 21
    asyncio.run(run())


def test_the_simulation_with_slots_protects_against_long_answers():
    rows = [(*row[:3], row[3]) for row in QUIET + BURSTS["long answers"]]
    slow = replace(SERVER, **{name: getattr(SERVER, name) * 1.1 for name in CONSTANTS})

    def quiet(queue):
        return quantile([r.first_token - row[0] for row, r in policy_sim.dispatch(rows, policy_sim.Policy("x", {}, queue), slow) if row[3] == "quiet"], 0.95)
    assert quiet((16384, {})) > 20 and quiet((16384, {}, 512)) < 3


def test_timeout_and_cancel_leave_nothing_behind():
    class Nothing:
        inc = dec = lambda self: None

    async def run():
        gate = Turnstile(10, {}, lambda tenant: Nothing())
        leave = await gate.enter("a", 10, 1, 1)
        with pytest.raises(TimeoutError):
            await gate.enter("b", 10, 1, 0.01)
        waiting = asyncio.create_task(gate.enter("b", 10, 1, 5))
        await asyncio.sleep(0)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        both = asyncio.create_task(gate.enter("c", 10, 1, 5))
        await asyncio.sleep(0)
        leave()           # "c" is sent on ...
        both.cancel()     # ... and its client hangs up in the same moment
        with pytest.raises(asyncio.CancelledError):
            await both
        leave()           # a second call does nothing
        assert gate.queue.pending == 0 and not gate.queue.lines
    asyncio.run(run())


def test_gateway_sends_the_quiet_tenant_before_the_rest_of_a_burst(tmp_path):
    seen = []

    async def complete(request):
        body = await request.json()
        seen.append(body["model"])
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        await asyncio.sleep(0.05)
        for data in stream_bytes(False):
            await response.write(data)
        return response

    async def run():
        upstream = web.Application()
        upstream.router.add_post("/v1/completions", complete)
        async with serve(upstream) as url:
            config = replace(load_config(CONFIG), upstream_url=url, log_path=tmp_path / "log.jsonl", fair_queue=(10, {}))
            async with serve(create_app(config)) as gateway, aiohttp.ClientSession() as client:
                async def send(group):
                    async with client.post(gateway + "/v1/completions", headers={"X-Group": group},
                                           json={"model": group, "prompt": "x" * 40, "max_tokens": 3}) as reply:
                        assert reply.status == 200
                        await reply.read()
                burst = [asyncio.create_task(send("burst")) for _ in range(6)]
                await asyncio.sleep(0.02)
                await asyncio.gather(send("quiet"), *burst)
                async with client.get(gateway + "/metrics") as reply:
                    metrics = await reply.text()
        assert "gateway_fair_queue_waiting" in metrics
    asyncio.run(run())
    assert len(seen) == 7 and seen.index("quiet") <= 2
    rows = [json.loads(line) for line in (tmp_path / "log.jsonl").read_text().splitlines()]
    assert max(r["queued_s"] for r in rows) > 0.1 and all(r["ttft_s"] >= r["queued_s"] for r in rows)


def test_simulated_burst_hurts_the_quiet_team_less():
    worst = [max(first - row[0] for row, _, first, _ in dispatch(QUIET + BURSTS["many chats"], limit) if row[3] == "quiet")
             for limit in (None, 16384)]
    assert worst[1] < worst[0] / 2


def test_a_request_that_gave_up_costs_its_tenant_nothing():
    queue = FairQueue(limit=10)
    queue.add("other", 10, 0, "running")
    assert queue.ready() == ["running"]
    for item in ("a", "gone", "b"):
        queue.add("impatient", 10, 90, item)
    for index in range(3):
        queue.add("other", 10, 90, index)
    queue.discard("impatient", "gone")
    queue.done(10)
    order = []
    while queue.lines:
        order += queue.ready()
        queue.done(10)
    assert order == ["a", 0, "b", 1, 2]
