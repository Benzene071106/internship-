"""Two notifiers and one PostgreSQL. One is killed, then the database."""
import asyncio
import json
import os
from pathlib import Path
import signal
import sys
from time import monotonic

import aiohttp
import pytest
import yaml

from incidents import notify
from postgres import postgres  # noqa: F401
from stress.ha_drill import free_port

ROOT = Path(__file__).resolve().parents[1]


class Pair:
    def __init__(self, folder, url):
        self.folder, self.url, self.ports, self.processes = folder, url, [free_port(), free_port()], [None, None]
        for number in range(2):
            (folder / f"{number}.yaml").write_text(yaml.safe_dump({
                "shared_state": True, "postmortems": str(folder / "notes"), "channels": [{"type": "file", "path": str(folder / "sent.jsonl")}]}))

    async def start(self, number):
        with (self.folder / f"{number}.log").open("ab") as log:
            self.processes[number] = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "incidents.notify", "--config", str(self.folder / f"{number}.yaml"), "--port",
                str(self.ports[number]), cwd=ROOT, env={**os.environ, "OPS_DATABASE_URL": self.url}, stdout=log, stderr=log)

    async def status(self, session, number, method="GET", path="/incidents", **options):
        try:
            async with session.request(method, f"http://127.0.0.1:{self.ports[number]}{path}", **options) as reply:
                return reply.status, await reply.text()
        except aiohttp.ClientError:
            return None, ""

    async def active(self, session):
        return [number for number in range(2) if (await self.status(session, number))[0] == 200]

    async def wait_active(self, session, wanted, seconds=20):
        end = monotonic() + seconds
        while (found := await self.active(session)) != wanted:
            assert monotonic() < end, (found, [(self.folder / f"{n}.log").read_text() for n in range(2)])
            await asyncio.sleep(0.1)

    async def alert(self, session, name, status="firing"):
        """Alertmanager tries again until a notifier takes the alert."""
        payload = {"alerts": [{"status": status, "fingerprint": name, "labels": {"alertname": name, "severity": "page"}}]}
        for attempt in range(100):
            if (await self.status(session, attempt % 2, "POST", "/alerts", json=payload))[0] == 200:
                return
            await asyncio.sleep(0.1)
        raise AssertionError("nobody took the alert")


@pytest.mark.skipif(sys.platform == "win32", reason="signals")
def test_the_second_notifier_takes_over_with_every_open_incident(tmp_path, postgres):  # noqa: F811
    async def exercise():
        pair = Pair(tmp_path, postgres.url)
        await pair.start(0)
        async with aiohttp.ClientSession() as session:
            try:
                await pair.wait_active(session, [0])
                await pair.start(1)
                await pair.alert(session, "First")
                await asyncio.sleep(1)
                assert await pair.active(session) == [0]
                pair.processes[0].kill()
                began = monotonic()
                await pair.wait_active(session, [1])
                assert monotonic() - began < 10
                opened = json.loads((await pair.status(session, 1))[1])["open"]
                assert [item["alertname"] for item in opened] == ["First"]
                await pair.alert(session, "First")  # Still firing. It must not page again.
                await pair.start(0)
                await asyncio.sleep(1)

                await asyncio.to_thread(postgres.kill)
                await pair.alert(session, "Second")  # The active one goes on from memory.
                await asyncio.sleep(1)
                assert await pair.active(session) == [1]
                await asyncio.to_thread(postgres.start)
                await asyncio.sleep(8)
                assert await pair.active(session) == [1]
                assert postgres.query("SELECT count(*) FROM incidents WHERE status = 'open'") == "2"

                pair.processes[1].send_signal(signal.SIGTERM)  # An update.
                await pair.processes[1].wait()
                await pair.wait_active(session, [0])
                await pair.alert(session, "Second", "resolved")
                await asyncio.sleep(1)
                assert postgres.query("SELECT count(*) FROM incidents WHERE status = 'open'") == "1"
                lines = [json.loads(line) for line in (tmp_path / "sent.jsonl").read_text().splitlines()]
                assert len(lines) == 3, lines  # Two opened, one resolved. Nobody was paged twice.
            finally:
                for process in pair.processes:
                    if process and process.returncode is None:
                        process.kill()
                        await process.wait()
    asyncio.run(exercise())


def test_shared_state_needs_an_address(monkeypatch):
    monkeypatch.delenv("OPS_DATABASE_URL", raising=False)
    with pytest.raises(ValueError, match="OPS_DATABASE_URL"):
        notify.make_notifier({"shared_state": True, "channels": [{"type": "file", "path": "x"}]})
