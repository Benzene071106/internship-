"""What is kept about people and tenants: the debug log, retention, deletion, and encryption on the way to vLLM."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys

import aiohttp
from aiohttp import web
import pytest
import yaml

from gateway.app import create_app, load_config
from gateway.debug_log import outline
from incidents.notify import IncidentBook
from test_gateway import CONFIG, serve, stream_bytes

ROOT = Path(__file__).resolve().parents[1]
SECRET = "my PAN is ABCDE1234F"


def configure(tmp_path, upstream, **extra):
    data = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    data.update(slos_path=str(CONFIG.with_name("slos.yaml")), log_path=str(tmp_path / "log.jsonl"), upstream_url=upstream, **extra)
    path = tmp_path / "gateway.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def vllm():
    async def answer(request):
        return web.Response(body=b"".join(stream_bytes(request.path.endswith("chat/completions"))), content_type="text/event-stream")
    app = web.Application()
    app.router.add_post("/v1/completions", answer)
    app.router.add_post("/v1/chat/completions", answer)
    return app


def soon(**time):
    return (datetime.now(timezone.utc) + timedelta(**time)).isoformat()


def test_the_debug_log_shows_the_shape_of_a_request_and_never_its_text(tmp_path):
    """Disclosure: read prompts, tool definitions, token ids or invented field names from the debug log."""
    path = tmp_path / "debug.jsonl"
    body = {"model": "m", "temperature": 0.5, "max_tokens": 5, SECRET: SECRET, "user": SECRET, "seed": 1234567,
            "messages": [{"role": "user", "content": SECRET}, {"role": "user", "content": SECRET}, {"role": SECRET, "content": [987654, 987655]}]}

    async def run():
        async with serve(vllm()) as url:
            config = load_config(configure(tmp_path, url, debug_log={"path": str(path), "tenants": ["alpha"], "until": soon(seconds=1.5)}))
            async with serve(create_app(config)) as base, aiohttp.ClientSession() as client:
                for group in ("alpha", "beta"):
                    async with client.post(base + "/v1/chat/completions", json=body, headers={"X-Group": group}) as reply:
                        assert reply.status == 200
                text = path.read_text(encoding="utf-8")
                await asyncio.sleep(1.8)
                assert not path.exists()  # It deletes itself, with or without traffic.
                async with client.post(base + "/v1/chat/completions", json=body, headers={"X-Group": "alpha"}) as reply:
                    assert reply.status == 200
                assert not path.exists()
                return text
    text = asyncio.run(run())
    for part in (SECRET, "PAN", "ABCDE", "987654", "1234567"):
        assert part not in text
    row, = map(json.loads, text.splitlines())
    shape = row["request"]
    assert row["group"] == "alpha" and shape["temperature"] == 0.5 and shape["max_tokens"] == 5
    first, second, third = shape["messages"]
    assert first["content"] == second["content"] and first["content"]["chars"] == len(SECRET)
    assert first["role"] == "user" and third["content"] == {"numbers": 2}
    if os.name != "nt":
        assert outline(SECRET, b"one") != outline(SECRET, b"two")  # Without the key, nobody can test a guess.


@pytest.mark.parametrize("bad", [{"until": "2099-01-01T00:00:00+00:00"}, {"until": "2026-01-01"}, {"tenants": []}, {"tenants": "alpha"},
                                 {"path": ""}, {"extra": 1}, {"until": None}])
def test_the_debug_log_cannot_be_left_on(tmp_path, bad):
    good = {"path": str(tmp_path / "debug"), "tenants": ["alpha"], "until": soon(hours=1)}
    load_config(configure(tmp_path, "http://127.0.0.1:9", debug_log=good))
    with pytest.raises(ValueError):
        load_config(configure(tmp_path, "http://127.0.0.1:9", debug_log={**good, **bad}))


def alert(name, group, status="firing"):
    return {"alerts": [{"status": status, "fingerprint": f"{name}{len(group)}", "labels": {"alertname": name, "group": group},
                        "annotations": {"summary": f"{group} is slow"}}]}


def test_old_incidents_are_deleted(tmp_path):
    now = [1_000_000.0]

    def book(**options):
        return IncidentBook(clock=lambda: now[0], state=tmp_path / "db", postmortems=tmp_path / "pm", join_s=0, **options)
    first = book(keep_days=30)
    for name in ("Old", "StillOpen"):
        first.ingest(alert(name, "alpha"))
    first.ingest(alert("Old", "alpha", "resolved"))
    old = next(tmp_path.glob("pm/*.md"))
    os.utime(old, (now[0], now[0]))
    now[0] += 29 * 86400
    first.prune()
    assert old.exists() and len(first.store.load()) == 2
    now[0] += 2 * 86400
    first.ingest(alert("New", "alpha"))
    first.ingest(alert("New", "alpha", "resolved"))
    first.prune()
    assert not old.exists() and sorted(row["alertname"] for row in first.store.load()) == ["New", "StillOpen"]
    assert {incident.alertname for incident in first.by_id.values()} == {"New", "StillOpen"}
    book().prune()  # Without a number, everything stays.
    assert len(first.store.load()) == 2


def forget(*args):
    return subprocess.run([sys.executable, "-m", "gateway.forget", *map(str, args)], cwd=ROOT, capture_output=True, text=True)


def test_one_tenant_can_be_forgotten(tmp_path):
    lines = [json.dumps({"group": group, "output_tokens": n}) for n, group in enumerate(("alpha", "beta", "alpha-2", "alpha"))]
    current, finished, other = (tmp_path / name for name in ("requests.jsonl", "requests-2026-12-22.jsonl", "requests-old.jsonl"))
    for path in (current, finished, other):
        path.write_text("\n".join([*lines, '{"group": "alpha", "torn']) + "\n", encoding="utf-8")
    os.utime(finished, (1000, 1000))
    clock = [1000.0]
    book = IncidentBook(clock=lambda: clock[0], state=tmp_path / "db", postmortems=tmp_path / "pm")
    for name, groups in (("Mine", ["alpha"]), ("Shared", ["beta", "alpha"]), ("Other", ["alpha-2"]), ("Open", ["alpha"])):
        for group in groups:
            book.ingest(alert(name, group))
        for group in groups if name != "Open" else ():
            book.ingest(alert(name, group, "resolved"))
    options = ("--log", current, "--incidents", tmp_path / "db", "--postmortems", tmp_path / "pm")

    result = forget("alpha", *options)
    assert result.returncode == 1 and "1 open incident" in result.stdout  # Work is left, and it says so.
    assert [json.loads(line)["group"] for line in finished.read_text(encoding="utf-8").splitlines()] == ["beta", "alpha-2"]
    assert finished.stat().st_mtime == 1000 and len(current.read_text(encoding="utf-8").splitlines()) == 5
    assert len(other.read_text(encoding="utf-8").splitlines()) == 5
    stored = {row["alertname"]: row for row in book.store.load()}
    assert set(stored) == {"Shared", "Other", "Open"}
    assert stored["Shared"]["also_affects"] == ["[deleted]"] and stored["Shared"]["summary"] == "[deleted] is slow"
    assert '"alpha' not in json.dumps(stored["Shared"]).replace("alpha-2", "") and stored["Other"]["group"] == "alpha-2"
    notes = "".join(path.read_text(encoding="utf-8") for path in (tmp_path / "pm").glob("*.md"))
    assert len(list((tmp_path / "pm").glob("*.md"))) == 2 and "alpha" not in notes.replace("alpha-2", "") and "alpha-2" in notes

    book.ingest(alert("Open", "alpha", "resolved"))
    assert forget("alpha", *options, "--current").returncode == 0
    assert "alpha" not in current.read_text(encoding="utf-8").replace("alpha-2", "")
    assert forget("alpha", "--log", tmp_path / "missing" / "requests.jsonl").returncode == 2


@pytest.mark.skipif(os.name == "nt", reason="uses the openssl command")
def test_the_gateway_checks_the_certificate_of_vllm(tmp_path):
    """Disclosure: read or change traffic between the Gateway and vLLM, posing as vLLM."""
    crt, key = tmp_path / "vllm.crt", tmp_path / "vllm.key"
    subprocess.run(["openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048", "-days", "1", "-subj", "/CN=localhost", "-addext",
                    "subjectAltName=DNS:localhost", "-keyout", key, "-out", crt], check=True, capture_output=True)
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(crt, key)

    async def status(trusted):
        runner = web.AppRunner(vllm())
        await runner.setup()
        await web.TCPSite(runner, "localhost", 0, ssl_context=context).start()
        async with serve(web.Application()) as free:
            port = int(free.rsplit(":", 1)[1])
        config = configure(tmp_path, f"https://localhost:{runner.addresses[0][1]}", port=port)
        env = {**os.environ, "SSL_CERT_FILE": str(crt) if trusted else os.devnull, "SSL_CERT_DIR": str(tmp_path / "none")}
        child = await asyncio.create_subprocess_exec(sys.executable, "-m", "gateway", "--config", str(config), cwd=ROOT, env=env)
        try:
            async with aiohttp.ClientSession() as client, asyncio.timeout(20):
                while True:
                    try:
                        async with client.post(f"http://127.0.0.1:{port}/v1/completions", json={"prompt": "x", "max_tokens": 1}) as reply:
                            return reply.status
                    except aiohttp.ClientConnectorError:
                        await asyncio.sleep(0.1)
        finally:
            child.terminate()
            await child.wait()
            await runner.cleanup()
    assert asyncio.run(status(True)) == 200
    assert asyncio.run(status(False)) in (502, 503)
