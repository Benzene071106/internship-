import asyncio
from pathlib import Path

import aiohttp
import yaml

from monitoring.demo.traffic import replay, workload
from tests.test_gateway import CONFIG, logs, mock_app, serve
from gateway.app import create_app, load_config
from dataclasses import replace


def test_profile_sends_both_fairness_groups_through_the_gateway(tmp_path):
    path = Path(__file__).resolve().parents[1] / "monitoring/demo/compose.yml"
    service = yaml.safe_load(path.read_text(encoding="utf-8"))["services"]["demo-traffic"]
    assert service["profiles"] == ["traffic"]
    assert service["depends_on"] == ["demo", "notifier"]

    async def run():
        arrivals = workload()
        first_per_tenant = {item.req.tenant: item for item in arrivals[:2]}
        assert first_per_tenant.keys() == {"AIML", "CSE"}
        async with serve(mock_app(delay=False)) as upstream:
            log = tmp_path / "gateway.jsonl"
            config = replace(load_config(CONFIG), upstream_url=upstream, log_path=log)
            async with serve(create_app(config)) as gateway, aiohttp.ClientSession() as client:
                assert await replay(client, gateway, first_per_tenant.values()) == 2
            assert {row["group"] for row in logs(log)} == {"AIML", "CSE"}

    asyncio.run(run())
