import asyncio
from collections import Counter
import csv
from dataclasses import replace
from datetime import datetime, timezone
import json
import random

import aiohttp
import pytest
import yaml

import gateway.app
from gateway import cost
from gateway.app import create_app, load_config
from gateway.rates import Rates, parse_rates
from stress.mock_vllm import Knobs, app, serve
from test_gateway import CONFIG


def test_requests_per_minute_allow_a_burst_then_the_average_rate():
    rates = Rates({}, {"a": 60}, 0)
    assert [rates.admit("a", 1, 0) for _ in range(60)] == [0] * 60
    assert rates.admit("a", 1, 0) == 1
    assert rates.admit("b", 1, 0) == 0  # No limit configured.
    admitted = sum(rates.admit("a", 1, tick / 10) == 0 for tick in range(1, 6001))  # Ten minutes of pushing.
    assert 600 <= admitted <= 601


def test_token_limit_charges_the_cap_then_the_real_use():
    rates = Rates({"a": 600}, {}, 0)
    assert rates.admit("a", 4000, 0) == 0
    assert rates.admit("a", 1, 0) == 340  # 3 400 tokens of debt at 10 per second.
    rates.settle("a", 4000, 100)
    assert rates.admit("a", 1, 0) == 0  # 500 left after the real 100.
    rates.settle("a", 1, 1100)
    assert rates.admit("a", 1, 0) == 60
    assert rates.admit("a", 1, 59.9) == 1 and rates.admit("a", 1, 60.1) == 0


def test_average_token_rate_holds_under_pressure():
    rates, randomness, now, used, running = Rates({"a": 6000}, {}, 0), random.Random(1), 0.0, 0, []
    while now < 3600:
        now += 0.05
        for item in [item for item in running if item[0] <= now]:
            running.remove(item)
            rates.settle("a", 256, item[1])
            used += item[1]
        if not rates.admit("a", 256, now):
            running.append((now + randomness.uniform(0.5, 8), randomness.randint(50, 1500)))
    assert 0.97 < used / (6000 * 61) < 1.03


@pytest.mark.parametrize("bad", [{"a": 0}, {"a": -1}, {"a": 1.5}, {"a": True}, {"a": "5"}, {1: 5}, [1], 5])
def test_policy_is_validated(bad):
    assert parse_rates({}) == ({}, {})
    for name in ("tokens_per_minute", "requests_per_minute"):
        with pytest.raises(ValueError, match=name):
            parse_rates({name: bad})


def test_gateway_returns_429_and_recovers(tmp_path, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(gateway.app, "monotonic", lambda: clock[0])
    policy = tmp_path / "policy.yaml"
    policy.write_text(yaml.safe_dump({"tokens_per_minute": {"a": 20}, "requests_per_minute": {"b": 2}}), encoding="utf-8")
    data = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    data.update(slos_path=str(CONFIG.with_name("slos.yaml")), policy_path=str(policy), auth="off")
    (tmp_path / "gateway.yaml").write_text(json.dumps(data), encoding="utf-8")

    async def run():
        async with serve(app(Knobs())) as backend:
            config = replace(load_config(tmp_path / "gateway.yaml"), upstream_url=backend, log_path=tmp_path / "log.jsonl")
            async with serve(create_app(config)) as url, aiohttp.ClientSession() as client:
                async def post(group):
                    async with client.post(url + "/v1/completions", headers={"X-Group": group},
                                           json={"prompt": "x", "max_tokens": 8}) as reply:
                        return reply.status, reply.headers.get("Retry-After"), await reply.text()
                # Each request really uses 8 prompt and 8 output tokens.
                assert [(await post("a"))[0] for _ in range(3)] == [200, 200, 429]
                status, retry, text = await post("a")
                assert (status, retry) == (429, "36") and "Per-minute limit" in text
                assert [(await post("b"))[0] for _ in range(3)] == [200, 200, 429]
                assert (await post("c"))[0] == 200
                clock[0] += 37
                assert (await post("a"))[0] == 200
    asyncio.run(run())
    rows = [json.loads(line) for line in (tmp_path / "log.jsonl").read_text(encoding="utf-8").splitlines()]
    assert Counter((row["group"], row["http_code"]) for row in rows) == {
        ("a", 200): 3, ("a", 429): 2, ("b", 200): 2, ("b", 429): 1, ("c", 200): 1}


def row(group, start, duration, **fields):
    return {"group": group, "ts_start": start, "e2e_s": duration, "http_code": 200, "prompt_tokens": 10, "output_tokens": 5, **fields}


MONDAY = datetime(2026, 12, 21, tzinfo=timezone.utc).timestamp()


def test_gpu_time_is_split_between_requests_in_flight():
    rows = [row("a", MONDAY, 10), row("b", MONDAY + 5, 10), row("b", MONDAY + 100, 4),
            row("c", MONDAY + 2, 50, http_code=429), row("d", MONDAY + 3, None)]
    seconds, busy = cost.share(rows)
    (week,) = busy
    assert week.date().isoformat() == "2026-12-21" and busy[week] == 19
    assert {tenant: value for (_, tenant), value in seconds.items()} == {"a": 7.5, "b": 11.5}


def test_replicas_and_period_boundaries():
    rows = [row("a", MONDAY - 6, 10, replica="r0"), row("b", MONDAY - 6, 10, replica="r1")]
    seconds, busy = cost.share(rows)
    assert sorted(busy.values()) == [8, 12]  # Two GPUs, 6 s before Monday and 4 s after.
    assert sum(seconds.values()) == 20
    daily, _ = cost.share([row("a", MONDAY + 86390, 86420)], "day")
    assert [round(value) for value in daily.values()] == [10, 86400, 10]


def test_shares_always_add_up_to_busy_time():
    randomness = random.Random(7)
    rows = [row(randomness.choice("abc"), MONDAY + randomness.uniform(0, 1e6), randomness.uniform(0.1, 400)) for _ in range(3000)]
    seconds, busy = cost.share(rows)
    spans, union, end = sorted((item["ts_start"], item["ts_start"] + item["e2e_s"]) for item in rows), 0.0, 0.0
    for start, stop in spans:  # Busy time worked out a second way: the length of the union of all intervals.
        union += max(0.0, stop - max(start, end))
        end = max(end, stop)
    assert sum(seconds.values()) == pytest.approx(union) == pytest.approx(sum(busy.values()))


def test_cost_command(tmp_path):
    log = tmp_path / "log.jsonl"
    log.write_text("".join(json.dumps(item) + "\n" for item in (row("a", MONDAY, 3600), row("b|x", MONDAY + 3600, 1800))) + "{broken",
                   encoding="utf-8")
    assert cost.main([str(log), "--rate", "200", "--currency", "INR", "--out", str(tmp_path / "out")]) == 0
    with (tmp_path / "out" / "cost.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [(item["tenant"], item["gpu_seconds"], item["cost"], item["share_of_busy"]) for item in rows] == [
        ("a", "3600.0", "200.0", "0.6667"), ("b|x", "1800.0", "100.0", "0.3333")]
    text = (tmp_path / "out" / "cost.md").read_text(encoding="utf-8")
    assert "200 INR per GPU-hour" in text and "b&#124;x" in text
    with pytest.raises(SystemExit):
        cost.main([str(log), "--currency", "INR", "--out", str(tmp_path)])
