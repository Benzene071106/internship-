import asyncio
import json
from dataclasses import replace

import aiohttp

from gateway.app import create_app, load_config
from gateway.quota import DAY, Quotas
from stress.mock_vllm import Knobs, app, serve


def test_utc_reset_and_usage():
    quotas = Quotas({"a": 5})
    quotas.record({"group": "a", "ts_start": DAY - 2, "prompt_tokens": 2, "output_tokens": 3}, DAY - 2)
    assert quotas.retry_after("a", DAY - 1.2) == 2
    assert quotas.retry_after("b", DAY - 1) is None
    assert quotas.retry_after("a", DAY) is None
    quotas.record({"group": "a", "ts_start": DAY - 1, "prompt_tokens": 5}, DAY)
    assert quotas.retry_after("a", DAY) is None


def test_budget_returns_429_and_retry_after(tmp_path):
    async def exercise():
        async with serve(app()) as backend:
            config = replace(load_config("configs/gateway.yaml"), upstream_url=backend,
                             log_path=tmp_path / "requests.jsonl", daily_token_budget={"a": 12})
            async with serve(create_app(config)) as gateway, aiohttp.ClientSession() as session:
                for expected in (200, 429):
                    async with session.post(gateway + "/v1/completions", headers={"X-Group": "a"},
                                            json={"prompt": "fixture", "max_tokens": 4}) as response:
                        assert response.status == expected
                        if expected == 429:
                            assert 1 <= int(response.headers["Retry-After"]) <= DAY
                        await response.read()
    asyncio.run(exercise())


def test_restore_skips_partial_and_malformed_log_lines(tmp_path, caplog):
    # GW-ST-05: a crash mid-write must not stop the gateway from starting.
    log = tmp_path / "requests.jsonl"
    good = {"group": "a", "ts_start": DAY + 10, "prompt_tokens": 3, "output_tokens": 4}
    log.write_text("\n".join([json.dumps(good), "[]", '{"group": 5, "ts_start": 1}',
                              '{"group": "a"}', '{"group": "a", "ts_st']), encoding="utf-8")
    quotas = Quotas({"a": 7})
    quotas.restore(log, DAY + 20)
    assert quotas.used["a"] == 7 and quotas.retry_after("a", DAY + 20) is not None
    assert "Skipped 4 unreadable gateway log lines" in caplog.text


def test_unknown_groups_share_one_metrics_label(tmp_path):
    # GW-ST-04: unauthenticated X-Group values must not create unbounded series.
    from gateway import app as gateway_module

    async def exercise():
        async with serve(app()) as backend:
            config = replace(load_config("configs/gateway.yaml"), upstream_url=backend,
                             log_path=tmp_path / "requests.jsonl", group_limits={"CSE": 4})
            async with serve(create_app(config)) as gateway, aiohttp.ClientSession() as session:
                for i in range(gateway_module.GROUP_SERIES_LIMIT + 20):
                    async with session.post(gateway + "/v1/completions", headers={"X-Group": f"g{i}"},
                                            json={"prompt": "fixture", "max_tokens": 2}) as response:
                        assert response.status == 200
                        await response.read()
                async with session.post(gateway + "/v1/completions", headers={"X-Group": "CSE"},
                                        json={"prompt": "fixture", "max_tokens": 2}) as response:
                    await response.read()
                async with session.get(gateway + "/metrics") as response:
                    text = await response.text()
        groups = {line.split('group="')[1].split('"')[0] for line in text.splitlines()
                  if line.startswith("gateway_requests_total{")}
        assert len(groups) <= gateway_module.GROUP_SERIES_LIMIT + 1
        assert "other" in groups and "CSE" in groups
        rows = [json.loads(line) for line in (tmp_path / "requests.jsonl").read_text().splitlines()]
        assert len({row["group"] for row in rows}) == gateway_module.GROUP_SERIES_LIMIT + 21
    asyncio.run(exercise())


def test_concurrent_requests_cannot_overshoot_budget(tmp_path):
    # GW-ST-06: 50 simultaneous requests against a 20-token budget used 600 tokens before the fix.
    async def exercise():
        async with serve(app(Knobs(latency=0.2))) as backend:
            config = replace(load_config("configs/gateway.yaml"), upstream_url=backend,
                             log_path=tmp_path / "requests.jsonl", daily_token_budget={"a": 20})
            async with serve(create_app(config)) as gateway, aiohttp.ClientSession() as session:
                async def one():
                    async with session.post(gateway + "/v1/completions", headers={"X-Group": "a"},
                                            json={"prompt": "fixture", "max_tokens": 4}) as response:
                        await response.read()
                        return response.status
                codes = await asyncio.gather(*(one() for _ in range(50)))
        rows = [json.loads(line) for line in (tmp_path / "requests.jsonl").read_text().splitlines()]
        used = sum((r["prompt_tokens"] or 0) + (r["output_tokens"] or 0) for r in rows if r["status"] == "ok")
        ok = [r for r in rows if r["status"] == "ok"]
        # Output caps are reserved; prompt tokens are known only after the upstream reports them,
        # so the overshoot is bounded by the prompt tokens of requests admitted together.
        assert codes.count(200) == len(ok) <= 20 // 4
        assert used <= 20 + sum(r["prompt_tokens"] for r in ok)
    asyncio.run(exercise())


def test_reservation_is_released_after_each_request(tmp_path):
    async def exercise():
        async with serve(app()) as backend:
            config = replace(load_config("configs/gateway.yaml"), upstream_url=backend,
                             log_path=tmp_path / "requests.jsonl", daily_token_budget={"a": 10_000})
            gw_app = create_app(config)
            quotas = next(r.handler.__self__.quotas for r in gw_app.router.routes()
                          if r.resource.canonical == "/v1/completions")
            async with serve(gw_app) as gateway, aiohttp.ClientSession() as session:
                for body in ({"prompt": "fixture", "max_tokens": 4}, {"prompt": "x"}, ["not an object"]):
                    async with session.post(gateway + "/v1/completions", headers={"X-Group": "a"},
                                            json=body) as response:
                        await response.read()
            return quotas
    quotas = asyncio.run(exercise())
    assert quotas.reserved["a"] == 0 and quotas.used["a"] > 0


def test_long_prompts_at_the_same_time_cannot_overshoot_the_budget(tmp_path):
    async def exercise():
        async with serve(app(Knobs(latency=0.3))) as backend:
            config = replace(load_config("configs/gateway.yaml"), upstream_url=backend,
                             log_path=tmp_path / "requests.jsonl", daily_token_budget={"a": 1000})
            async with serve(create_app(config)) as gateway, aiohttp.ClientSession() as session:
                async def send():
                    async with session.post(gateway + "/v1/completions", headers={"X-Group": "a"},
                                            json={"prompt": "word" * 600, "max_tokens": 1}) as response:
                        return response.status
                assert sorted(await asyncio.gather(*(send() for _ in range(5)))) == [200, 200, 429, 429, 429]
    asyncio.run(exercise())
