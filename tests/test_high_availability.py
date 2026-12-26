"""Draining, the backup scripts, and what the Kubernetes files promise. The full drill is stress/ha_drill.py."""
import asyncio
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
from time import monotonic, sleep

import aiohttp
import pytest
import yaml

from gateway.app import load_config
from postgres import postgres  # noqa: F401
from stress import ha_drill

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "deploy/k8s/base"


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM")
def test_a_stopping_gateway_serves_what_open_connections_still_send(tmp_path):
    async def exercise():
        servers = ha_drill.Servers()
        await servers.start()
        fleet = ha_drill.Fleet(tmp_path, None, servers.ports)
        config = tmp_path / "gateway-0.yaml"  # One Gateway alone, without a database.
        config.write_text(re.sub("shared_limits.*\n", "", config.read_text()))
        fleet.url = "unused"
        await fleet.start(0)
        url = f"http://127.0.0.1:{fleet.ports[0]}"
        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=1)) as session:
            async def ready():
                try:
                    async with session.get(url + "/health") as reply:
                        return reply.status == 200
                except aiohttp.ClientConnectorError:
                    return False

            async def ask():
                async with session.post(url + "/v1/completions", json={"model": "a", "prompt": "x", "stream": True}) as reply:
                    return reply.headers.get("Connection"), b"[DONE]" in await reply.read()
            assert await ha_drill.until(ready, 30) is not None
            running = asyncio.create_task(ask())
            await asyncio.sleep(0.3)
            fleet.processes[0].send_signal(signal.SIGTERM)
            assert await running == (None, True)
            assert await ask() == ("close", True)  # On the same connection, after the signal.
            assert not await ready()
            assert await asyncio.wait_for(fleet.processes[0].wait(), 15) == 0
        for runner in servers.runners:
            await runner.cleanup()
    asyncio.run(exercise())


def test_a_restored_database_has_every_change_until_it_was_lost(postgres):  # noqa: F811
    folder = postgres.folder / "backup"
    postgres.command("mkdir", folder)
    environment = {**os.environ, "BACKUP_DIR": str(folder), "PGHOST": "127.0.0.1", "PGPORT": str(postgres.port), "PGUSER": "ops",
                   "PATH": f"{Path(postgres.program('postgres')).parent}:{os.environ['PATH']}"}

    def script(name, *arguments):
        return subprocess.Popen([BASE / "postgres" / name, *arguments], env=environment, user=postgres.user, cwd=postgres.folder,
                                stderr=subprocess.PIPE, text=True)
    copier = script("backup.sh")
    try:
        end = monotonic() + 30
        while not list(folder.glob("run-*Z/complete")):
            assert monotonic() < end
            sleep(0.1)
        postgres.query("CREATE TABLE proof AS SELECT generate_series(1, 5000) AS n")
        sleep(1)
        postgres.kill()
    finally:
        copier.terminate()
        copier.communicate()
    refused = script("restore.sh", postgres.data)
    assert "already holds a database" in refused.communicate()[1] and refused.returncode == 1
    postgres.data.rename(postgres.folder / "lost")
    restored = script("restore.sh", postgres.data)
    assert restored.communicate() and restored.returncode == 0
    postgres.start()
    assert postgres.query("SELECT count(*) FROM proof") == "5000"


def documents(name):
    return {(item["kind"], item["metadata"]["name"]): item for item in yaml.safe_load_all((BASE / name).read_text(encoding="utf-8"))}


def test_kubernetes_runs_as_many_gateways_as_share_the_limits():
    gateway = documents("gateway.yaml")["StatefulSet", "gateway"]["spec"]
    config = yaml.safe_load((BASE / "gateway.config.yaml").read_text(encoding="utf-8"))
    assert gateway["replicas"] == config["shared_limits"]["gateways"] == 2
    assert gateway["template"]["spec"]["terminationGracePeriodSeconds"] > config["drain_s"] > config["timeout_s"]
    test = yaml.safe_load((ROOT / "deploy/k8s/kind/gateway.yaml").read_text(encoding="utf-8"))
    assert test.pop("group_limits") and test == config


def test_wrong_drain_times_are_refused(tmp_path):
    ha_drill.Fleet(tmp_path, None, [1, 2])
    path = tmp_path / "gateway-0.yaml"
    assert load_config(path).drain_s == 30
    for wrong in ("0", "-1", "true", ".inf", "x"):
        broken = tmp_path / "broken.yaml"
        broken.write_text(path.read_text().replace("drain_s: 30", f"drain_s: {wrong}"))
        with pytest.raises(ValueError, match="drain_s"):
            load_config(broken)


def test_the_published_drill_passed():
    report = json.loads((ROOT / "docs/evidence/ha_drill.json").read_text(encoding="utf-8"))
    assert report["passed"] and not ha_drill.problems(report["drills"])
