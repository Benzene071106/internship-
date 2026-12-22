"""Shared fixtures for the attack tests. Run them alone with: python -m pytest tests/security"""
import asyncio
from contextlib import asynccontextmanager
from hashlib import sha256
import json
import logging
from pathlib import Path
from secrets import token_urlsafe
import sys

import aiohttp
from aiohttp import web
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

import console.server as console  # noqa: E402
from gateway.app import create_app, load_config  # noqa: E402
from test_gateway import CONFIG, serve, stream_bytes  # noqa: E402


def digest(value):
    return sha256(value.encode()).hexdigest()


class Vault:
    """Issues credentials and remembers them, so teardown can search every file and log line for them."""

    def __init__(self, root, caplog):
        self.root, self.caplog, self.issued, self.configs, self.scanned = root, caplog, [], set(), []

    def remember(self, value):
        self.issued.append(value)
        return value

    def key(self):
        return self.remember(token_urlsafe(32))

    def config(self, path):
        """Configuration may hold digests. It may never hold a plaintext credential."""
        self.configs.add(path)
        return path

    def leaks(self):
        found, self.scanned = [], []
        texts = [("captured log", self.caplog.text, False)]
        for path in sorted(p for p in self.root.rglob("*") if p.is_file()):
            texts.append((path.name, path.read_text(encoding="utf-8", errors="replace"), path in self.configs))
            self.scanned.append(path.name)
        for name, text, digests_allowed in texts:
            for value in self.issued:
                if value in text or (not digests_allowed and digest(value) in text.lower()):
                    found.append(name)
        return found


@pytest.fixture
def vault(tmp_path, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("OPS_AUDIT_LOG", str(tmp_path / "audit.jsonl"))
    value = Vault(tmp_path, caplog)
    yield value
    assert value.leaks() == [], "a credential or its digest reached a log"


class Upstream:
    def __init__(self):
        self.bodies, self.headers = [], []
        self.arrived, self.sent = asyncio.Event(), asyncio.Event()
        self.gate = self.events = None  # Optional: hold every answer, after sending these events.

    def app(self):
        async def complete(request):
            self.bodies.append(await request.json())
            self.headers.append(request.headers.copy())
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            self.arrived.set()
            if self.gate is not None:
                for event in self.events or ():
                    await response.write(b"data: " + json.dumps(event).encode() + b"\n\n")
                self.sent.set()
                await self.gate.wait()
            for chunk in stream_bytes(request.path.endswith("/chat/completions")):
                await response.write(chunk)
            return response
        app = web.Application()
        app.router.add_post("/v1/completions", complete)
        app.router.add_post("/v1/chat/completions", complete)
        return app


@pytest.fixture
def gateway(tmp_path, vault):
    """Start a Gateway with tenants alpha and beta. Yields (client, url, keys, upstream, log path)."""
    @asynccontextmanager
    async def start(records=None, **settings):
        keys = {name: vault.key() for name in ("alpha", "beta")}
        data = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
        data.pop("auth", None)
        data.update(slos_path=str(CONFIG.with_name("slos.yaml")), log_path=str(tmp_path / "requests.jsonl"), timeout_s=4,
                    tenants=[{"name": name, "keys": [{"id": "k", "sha256": digest(key)}]} for name, key in keys.items()])
        data["tenants"] += records or []
        data.update(settings)
        upstream = Upstream()
        async with serve(upstream.app()) as upstream_url:
            data["upstream_url"] = upstream_url
            path = vault.config(tmp_path / "gateway.yaml")
            path.write_text(yaml.safe_dump(data), encoding="utf-8")
            async with serve(create_app(load_config(path))) as url, aiohttp.ClientSession() as client:
                yield client, url, keys, upstream, tmp_path / "requests.jsonl"
    return start


class Prom:
    """Prometheus stand-in holding data for two tenants and several look-alikes of alpha."""
    label = "test"
    GROUPS = {"alpha": "7", "beta": "78123", "Alpha": "78124", "alpha ": "78125", "\u0430lpha": "78126"}

    async def instant(self, session, expr):
        if expr == console.VECTORS["alerts"]:
            return [{"metric": {"alertname": "PrivateAlert", "group": "beta", "note": "78127"}}]
        return [{"metric": {"group": group}, "value": [0, value]} for group, value in self.GROUPS.items()]

    async def range(self, session, expr):
        return [{"values": [[0, "88051"]]}]


@pytest.fixture
def ops_console(tmp_path, vault, monkeypatch):
    """Start a Console with one key per role and a key scoped to each tenant. Yields (client, url, keys)."""
    monkeypatch.setattr(console, "slo_targets", lambda: {"alpha": 4, "beta": 987654})
    monkeypatch.setattr(console, "curves", lambda: {"curves": []})
    monkeypatch.setattr(console, "whatif", lambda prompt, output, concurrency, group: {"group": group})
    monkeypatch.setattr(console, "blame_example", lambda: {"source": "synthetic"})

    @asynccontextmanager
    async def start():
        keys = {name: vault.key() for name in ("viewer", "operator", "admin", "alpha", "beta")}
        rows = [f"{role} - {digest(keys[role])}" for role in ("viewer", "operator", "admin")]
        rows += [f"operator {tenant} {digest(keys[tenant])}" for tenant in ("alpha", "beta")]
        path = vault.config(tmp_path / "console_keys")
        path.write_text("\n".join(rows) + "\n", encoding="utf-8")
        monkeypatch.setenv("OPS_CONSOLE_KEYS_FILE", str(path))
        async with serve(console.create_app(Prom())) as url, aiohttp.ClientSession() as client:
            yield client, url, keys
    return start


def bearer(key):
    return {"Authorization": f"Bearer {key}"}


async def raw(url, data, timeout=5):
    """Send exact bytes, because HTTP clients tidy up the malformed requests these tests need."""
    reader, writer = await asyncio.open_connection("127.0.0.1", int(url.rsplit(":", 1)[1]))
    try:
        writer.write(data)
        await writer.drain()
        reply = await asyncio.wait_for(reader.read(), timeout)
    except ConnectionError:
        reply = b""
    finally:
        writer.close()
    return int(reply.split(b" ", 2)[1]) if reply.startswith(b"HTTP/") else None, reply


def request_bytes(method, target, *headers, body=b""):
    lines = [f"{method} {target} HTTP/1.1", "Host: test", "Connection: close", *headers]
    if body:
        lines += ["Content-Type: application/json", f"Content-Length: {len(body)}"]
    return "\r\n".join(lines).encode("latin-1") + b"\r\n\r\n" + body
