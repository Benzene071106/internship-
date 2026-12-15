import asyncio
from dataclasses import replace

import aiohttp

from gateway.app import create_app, load_config
from gateway.quota import DAY, Quotas
from stress.mock_vllm import app, serve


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
