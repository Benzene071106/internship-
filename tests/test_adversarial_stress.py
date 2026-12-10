"""Bounded seeded adversarial checks; never contacts a DGX or external service."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import math
import random
import sqlite3

import aiohttp
from aiohttp import web
from prometheus_client.parser import text_string_to_metric_families
import pytest

from gateway.app import create_app, load_config, Gateway
from gateway.sse import Events
from twinloop.audit import SQLiteAuditStore, AuditFilter
from twinloop import openloop
from eval.score_detection import Incident, Alert, match_alerts
from test_gateway import CONFIG, serve, logs, stream_bytes


@pytest.mark.parametrize("seed", range(100))
def test_sse_arbitrary_packet_boundaries_preserve_unicode_and_events(seed):
    rng = random.Random(seed)
    expected = [json.dumps({"choices": [{"text": "\u03bb\u4e2d\U0001f642" * (i + 1)}]},
                           ensure_ascii=False).encode() for i in range(8)] + [b"[DONE]"]
    wire = b"".join(b": keepalive\r\n" + b"data: " + value + b"\r\n\r\n" for value in expected)
    parser = Events()
    actual = []
    offset = 0
    while offset < len(wire):
        end = offset + rng.randint(1, 47)
        actual.extend(parser.feed(wire[offset:end]))
        offset = end
    assert actual == expected
    assert parser.tail == b"" and parser.data == []


@pytest.mark.parametrize("streaming", [False, True])
def test_128_concurrent_requests_keep_labels_errors_and_counts(tmp_path, streaming):
    async def scenario():
        async def mock(request):
            body = await request.json()
            if body["model"] == "fail":
                return web.json_response({"error": "synthetic"}, status=503)
            return web.Response(body=b"".join(stream_bytes(False)), content_type="text/event-stream")
        app = web.Application()
        app.router.add_post("/v1/completions", mock)
        path = tmp_path / "requests.jsonl"
        async with serve(app) as upstream:
            cfg = replace(load_config(CONFIG), upstream_url=upstream, log_path=path, timeout_s=30)
            async with serve(create_app(cfg)) as gateway, aiohttp.ClientSession(
                    connector=aiohttp.TCPConnector(limit=0)) as client:
                async def one(i):
                    async with client.post(gateway + "/v1/completions",
                            json={"model": "fail" if i % 5 == 0 else "ok", "stream": streaming},
                            headers={"X-Trace-Id": f"stress-{i}", "X-Group": f"g{i % 4}",
                                     "X-Probe": str(i % 2)}) as response:
                        payload = await response.read()
                        assert response.status == (503 if i % 5 == 0 else 200)
                        assert response.headers["X-Trace-Id"] == f"stress-{i}"
                        assert payload
                await asyncio.wait_for(asyncio.gather(*(one(i) for i in range(128))), 30)
                async with client.get(gateway + "/metrics") as response:
                    samples = [s for f in text_string_to_metric_families(await response.text()) for s in f.samples]
        records = logs(path)
        assert len(records) == 128 and len({r["trace_id"] for r in records}) == 128
        assert sum(r["status"] == "error" for r in records) == 26
        for r in records:
            i = int(r["trace_id"].split("-")[1])
            assert (r["group"], r["probe"]) == (f"g{i % 4}", str(i % 2))
        assert all(s.value == 0 for s in samples if s.name == "gateway_inflight")
        assert sum(s.value for s in samples if s.name == "gateway_requests_total") == 128
        assert sum(s.value for s in samples if s.name == "gateway_ttft_seconds_count") == 102
    asyncio.run(scenario())


def test_32_disconnects_release_inflight_and_write_each_log(tmp_path, monkeypatch):
    async def scenario():
        recorded = asyncio.Event()
        release = asyncio.Event()
        count = 0
        original = Gateway.record
        def observe(self, record):
            nonlocal count
            original(self, record)
            count += 1
            if count == 32:
                recorded.set()
        monkeypatch.setattr(Gateway, "record", observe)
        async def mock(request):
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            await response.write(stream_bytes(False)[1])
            await release.wait()
            return response
        app = web.Application()
        app.router.add_post("/v1/completions", mock)
        path = tmp_path / "requests.jsonl"
        async with serve(app) as upstream:
            cfg = replace(load_config(CONFIG), upstream_url=upstream, log_path=path)
            async with serve(create_app(cfg)) as gateway, aiohttp.ClientSession(
                    connector=aiohttp.TCPConnector(limit=0)) as client:
                async def abandon(i):
                    response = await client.post(gateway + "/v1/completions", json={"stream": True},
                                                 headers={"X-Trace-Id": str(i)})
                    await response.content.readexactly(len(stream_bytes(False)[1]))
                    response.close()
                try:
                    await asyncio.wait_for(asyncio.gather(*(abandon(i) for i in range(32))), 20)
                    await asyncio.wait_for(recorded.wait(), 10)
                    async with client.get(gateway + "/metrics") as response:
                        text = await response.text()
                    assert 'gateway_inflight{group="default"} 0.0' in text
                finally:
                    release.set()
        rows = logs(path)
        assert len(rows) == 32 and all(r["status"] == "error" for r in rows)
    asyncio.run(scenario())


def test_sqlite_concurrent_writers_rollback_and_injection_safe_filters(tmp_path):
    path = tmp_path / "audit.sqlite"
    def worker(worker_id):
        db = SQLiteAuditStore(path, clock=lambda: 100)
        for i in range(50):
            db.record_event("m", f"worker-{worker_id}", {"i": i, "unicode": "\u03bb"})
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(worker, range(8)))
    db = SQLiteAuditStore(path)
    rows = db.query()
    assert len(rows) == 400
    assert {r.id for r in rows} == set(range(1, 401))
    assert {(r.subject, r.payload["i"]) for r in rows} == {
        (f"worker-{j}", i) for j in range(8) for i in range(50)}
    for bad in [math.nan, math.inf, -math.inf]:
        with pytest.raises(ValueError):
            db.record_event("m", "invalid", {"value": bad})
    assert db.query(AuditFilter(subject="' OR 1=1 --")) == []
    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("DELETE FROM events")
    assert len(db.query()) == 400


@pytest.mark.parametrize("seed", range(50))
def test_alert_matching_agrees_with_exhaustive_small_graph_oracle(seed):
    rng = random.Random(seed)
    truth = [Incident(str(i), "burst", rng.choice(["a", "b"]), rng.randrange(5), 6) for i in range(5)]
    alerts = [Alert(str(i), rng.choice(["a", "b"]), "burst", str(i), rng.randrange(7), 1)
              for i in range(5)]
    def brute(i, used):
        if i == len(alerts):
            return 0
        alert = alerts[i]
        choices = [j for j, row in enumerate(truth) if j not in used and row.group == alert.group
                   and row.start <= alert.first_received < row.end]
        return max([brute(i+1, used)] + [1 + brute(i+1, used | {j}) for j in choices])
    matches = match_alerts(truth, alerts)
    assert len(set(matches.values())) == len(matches) == brute(0, set())


@pytest.mark.parametrize("seed", range(20))
@pytest.mark.parametrize("cap", [1, 3, 8])
def test_des_matches_independent_remaining_work_oracle(seed, cap, monkeypatch):
    rng = random.Random(seed)
    arrivals = sorted(rng.random() * 10 for _ in range(30))
    duration = 12
    class Curve:
        def kv_capacity(self, shape): return cap
        def predict(self, shape, n): return {"out_tok_per_s": 10*n/(1+n)}
    pending, active = [], []
    now = 0.
    index = completed = peak = 0
    waits = []
    while index < len(arrivals) or active or pending:
        speed = 10/(1+len(active)) if active else 0
        arrival = arrivals[index] if index < len(arrivals) else math.inf
        departure = now + min(active)/speed if active else math.inf
        tick = min(arrival, departure)
        active = [max(0, work - (tick-now)*speed) for work in active]
        now = tick
        if departure <= arrival:
            active.pop(0)
            completed += now < duration
        else:
            pending.append(arrival)
            index += 1
        while pending and len(active) < cap:
            waits.append(now-pending.pop(0))
            active.append(2.)
        peak = max(peak, len(active))
    monkeypatch.setattr(openloop, "poisson_arrivals", lambda *args: iter(arrivals))
    observed = openloop.simulate(Curve(), (8, 2), 1, duration, seed, prefill=lambda *args: .1)
    assert observed.arrivals == 30 and observed.completions == completed
    assert observed.max_inflight == peak <= cap
    assert observed.mean_queue_wait_s == pytest.approx(sum(waits)/30, abs=1e-9)
    assert observed.ttft_p95_s == pytest.approx(sorted(waits)[28]+.1, abs=1e-9)
