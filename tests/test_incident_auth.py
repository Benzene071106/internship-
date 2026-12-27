import asyncio
import os
import shutil
import socket
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from secrets import token_urlsafe

import aiohttp
import pytest
import yaml

from incidents import notify
from incidents.auth import Keys
from incidents.notify import FileChannel, IncidentBook, Notifier, create_app
from test_gateway import serve

ROOT = Path(__file__).resolve().parents[1]
ALERT = {"alerts": [{"status": "firing", "fingerprint": "f", "labels": {"alertname": "Example", "group": "alpha"}}]}


def line(name, scope, key):
    return f"{name} {scope} {sha256(key.encode()).hexdigest()}\n"


@pytest.fixture
def setup(tmp_path):
    keys = {name: token_urlsafe(32) for name in ("asha", "ravi", "alertmanager")}
    path = tmp_path / "keys"
    path.write_text(line("asha", "operator", keys["asha"]) + line("ravi", "operator", keys["ravi"])
                    + line("alertmanager", "alerts", keys["alertmanager"]), encoding="utf-8")
    notifier = Notifier([FileChannel(tmp_path / "log")], IncidentBook(postmortems=tmp_path / "pm"))
    return keys, path, notifier, create_app(notifier, Keys(path, notifier.book.registry))


async def call(client, method, url, key=None, **options):
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    async with client.request(method, url, headers=headers, **options) as reply:
        return reply.status, await reply.text()


def test_scopes_and_the_name_in_the_timeline(setup):
    """Spoofing: post alerts, read or resolve incidents without the right key, or act under another name."""
    keys, _, notifier, app = setup

    async def run():
        async with serve(app) as url, aiohttp.ClientSession() as client:
            for key, expected in ((None, 401), ("wrong", 401), (keys["asha"], 403), (keys["alertmanager"], 200)):
                assert (await call(client, "POST", url + "/alerts", key, json=ALERT))[0] == expected
            while not notifier.book.incidents:
                await asyncio.sleep(0.01)
            incident, = notifier.book.open_incidents()
            for key, expected in ((None, 401), ("wrong", 401), (keys["alertmanager"], 403), (keys["asha"], 200)):
                assert (await call(client, "GET", url + "/incidents", key))[0] == expected
            target = f"{url}/incidents/{incident.id}"
            for action in ("ack", "assign", "resolve"):
                for key, expected in ((None, 401), (keys["alertmanager"], 403)):
                    assert (await call(client, "POST", f"{target}/{action}", key, json={"who": "asha"}))[0] == expected
            assert [entry["event"] for entry in incident.timeline] == ["opened"]
            assert (await call(client, "POST", target + "/ack", keys["asha"], json={"who": "ravi"}))[0] == 200
            assert (await call(client, "POST", target + "/resolve", keys["ravi"], json={"note": "fixed"}))[0] == 200
            assert [entry["who"] for entry in incident.timeline] == ["Alertmanager", "asha", "ravi"]
            assert (await call(client, "GET", url + "/healthz"))[0] == 200
            metrics = (await call(client, "GET", url + "/metrics"))[1]
            assert 'incident_api_rejections_total{reason="scope"} 5.0' in metrics
            assert (await call(client, "GET", url + "/no-such-route"))[0] == 401
    asyncio.run(run())


def test_keys_rotate_without_a_restart_and_a_broken_file_keeps_the_old_ones(setup, capsys):
    keys, path, _, app = setup

    async def run():
        async with serve(app) as url, aiohttp.ClientSession() as client:
            async def status(name):
                return (await call(client, "GET", url + "/incidents", keys[name]))[0]

            def replace(text):
                staged = path.with_suffix(".new")
                staged.write_text(text, encoding="utf-8")
                staged.replace(path)
            keys["new"] = token_urlsafe(32)
            replace(line("asha", "operator", keys["asha"]) + line("new", "operator", keys["new"]))
            assert [await status(name) for name in ("asha", "new", "ravi")] == [200, 200, 401]
            for broken in ("", "asha operator nothex\n", "asha root " + "0" * 64):
                replace(broken)
                assert [await status(name) for name in ("asha", "ravi")] == [200, 401]
            path.unlink()
            assert await status("asha") == 200
    asyncio.run(run())
    log = capsys.readouterr().err
    assert "keeping previous keys" in log and not any(key in log for key in keys.values())


@pytest.mark.parametrize("body", [b"[" * 100_000, b"{", b"\xff", b"[]", b'{"alerts": 1}'])
def test_hostile_bodies_are_client_errors(setup, body):
    keys, _, notifier, app = setup

    async def run():
        async with serve(app) as url, aiohttp.ClientSession() as client:
            assert (await call(client, "POST", url + "/alerts", keys["alertmanager"], data=body))[0] == 400
            notifier.book.ingest(ALERT)
            incident, = notifier.book.open_incidents()
            assert (await call(client, "POST", f"{url}/incidents/{incident.id}/ack", keys["asha"], data=body))[0] in {200, 400}
    asyncio.run(run())


def test_open_access_beyond_this_machine_must_be_explicit(tmp_path):
    registry = IncidentBook().registry
    assert notify.api_keys({}, "127.0.0.1", registry) is None
    assert notify.api_keys({"auth": "off"}, "0.0.0.0", registry) is None
    assert notify.api_keys(notify.load_config(ROOT / "monitoring/demo/notifier.yml"), "0.0.0.0", registry) is None
    for config in ({}, {"auth": "required"}, {"auth": "on"}):
        with pytest.raises(ValueError, match="keys_file"):
            notify.api_keys(config, "0.0.0.0", registry)
    for content in ("", "asha operator\n", line("asha", "operator", "k") * 2):
        (tmp_path / "keys").write_text(content, encoding="utf-8")
        with pytest.raises(ValueError):
            notify.api_keys({"keys_file": str(tmp_path / "keys")}, "127.0.0.1", registry)
    with pytest.raises(OSError):
        notify.api_keys({"keys_file": str(tmp_path / "missing")}, "127.0.0.1", registry)


def test_key_command(tmp_path):
    def command(*args):
        return subprocess.run([sys.executable, "-m", "incidents.auth", "new", *args], capture_output=True, text=True, cwd=ROOT)
    path = tmp_path / "keys"
    issued = [command("asha", "--file", str(path)), command("alertmanager", "--scope", "alerts", "--file", str(path))]
    keys = [result.stdout.splitlines()[0].split(": ")[1] for result in issued]
    assert path.read_text(encoding="utf-8") == line("asha", "operator", keys[0]) + line("alertmanager", "alerts", keys[1])
    assert command("two words").returncode == 2


@pytest.mark.skipif(not (shutil.which("alertmanager") or (Path.home() / "opt/bin/alertmanager").exists()),
                    reason="Alertmanager required")
def test_real_alertmanager_authenticates_with_its_key_file(setup, tmp_path):
    keys, _, notifier, app = setup
    binary = shutil.which("alertmanager") or str(Path.home() / "opt/bin/alertmanager")
    (tmp_path / "notifier_key").write_text(keys["alertmanager"], encoding="utf-8")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    async def run():
        async with serve(app) as url, aiohttp.ClientSession() as client:
            config = {"route": {"receiver": "incidents", "group_wait": "0s"}, "receivers": [{"name": "incidents", "webhook_configs": [
                {"url": url + "/alerts", "http_config": {"authorization": {"credentials_file": str(tmp_path / "notifier_key")}}}]}]}
            (tmp_path / "alertmanager.yml").write_text(yaml.safe_dump(config), encoding="utf-8")
            process = await asyncio.create_subprocess_exec(
                binary, f"--config.file={tmp_path / 'alertmanager.yml'}", f"--storage.path={tmp_path / 'data'}",
                f"--web.listen-address=127.0.0.1:{port}", "--cluster.listen-address=", stderr=asyncio.subprocess.DEVNULL)
            try:
                async with asyncio.timeout(20):
                    while True:
                        try:
                            status, _ = await call(client, "POST", f"http://127.0.0.1:{port}/api/v2/alerts",
                                                   json=[{"labels": {"alertname": "FromAlertmanager", "group": "alpha"}}])
                            if status == 200:
                                break
                        except aiohttp.ClientConnectorError:
                            pass
                        await asyncio.sleep(0.1)
                    while not notifier.book.incidents:
                        await asyncio.sleep(0.05)
            finally:
                process.terminate()
                await process.wait()
    asyncio.run(run())
    assert [incident.alertname for incident in notifier.book.open_incidents()] == ["FromAlertmanager"]
