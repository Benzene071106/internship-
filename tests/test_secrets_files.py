import asyncio
from contextlib import asynccontextmanager

import pytest

from test_gateway_auth import gateway


def test_secret_file_preserves_whitespace_except_newlines(tmp_path, monkeypatch):
    from audit.secrets import read_secret

    path = tmp_path / "value"
    path.write_bytes(b" sample \r\n")
    monkeypatch.setenv("DEMO_VALUE_FILE", str(path))
    assert read_secret("DEMO_VALUE") == " sample "
    monkeypatch.delenv("DEMO_VALUE_FILE")
    monkeypatch.setenv("DEMO_VALUE", "direct")
    assert read_secret("DEMO_VALUE") == "direct"


def test_both_settings_fail_gateway_startup(tmp_path, monkeypatch):
    monkeypatch.setenv("OPS_API_KEY", "")
    monkeypatch.setenv("OPS_API_KEY_FILE", str(tmp_path / "absent"))

    async def run():
        with pytest.raises(ValueError, match="OPS_API_KEY and OPS_API_KEY_FILE"):
            async with gateway(tmp_path, {"alpha": "testalpha", "beta": "testbeta"}):
                pass
    asyncio.run(run())


def test_gateway_uses_file_secret_upstream(tmp_path, monkeypatch):
    from secrets import token_urlsafe

    token = token_urlsafe()
    path = tmp_path / "upstream"
    path.write_text(token + "\n", encoding="utf-8")
    monkeypatch.delenv("OPS_API_KEY", raising=False)
    monkeypatch.setenv("OPS_API_KEY_FILE", str(path))
    from gateway.app import Gateway
    from test_gateway import CONFIG

    async def run():
        from gateway.app import load_config
        import yaml

        config = tmp_path / "gateway.yaml"
        settings = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
        settings["log_path"] = str(tmp_path / "requests")
        settings["slos_path"] = str(CONFIG.with_name("slos.yaml"))
        config.write_text(yaml.safe_dump(settings), encoding="utf-8")
        instance = Gateway(load_config(config))
        async with asynccontextmanager(instance.resources)(None):
            if instance.session.headers.get("Authorization") != "Bearer " + token:
                pytest.fail("Gateway did not send the expected upstream credential", pytrace=False)
    asyncio.run(run())


def test_notifier_validates_file_conflict_when_constructed(tmp_path, monkeypatch):
    from incidents.notify import WebhookChannel

    monkeypatch.setenv("TEST_WEBHOOK", "direct")
    monkeypatch.setenv("TEST_WEBHOOK_FILE", str(tmp_path / "absent"))
    with pytest.raises(ValueError, match="TEST_WEBHOOK and TEST_WEBHOOK_FILE"):
        WebhookChannel("TEST_WEBHOOK")


def test_console_keeps_existing_password_file_and_rejects_conflict(tmp_path, monkeypatch):
    from console.server import create_app

    path = tmp_path / "password"
    path.write_bytes(b" sample \n")
    monkeypatch.setenv("PROM_PASSWORD_FILE", str(path))
    monkeypatch.setenv("PROM_USER", "user")
    monkeypatch.setenv("PROM_PASSWORD", "other")
    with pytest.raises(ValueError, match="PROM_PASSWORD and PROM_PASSWORD_FILE"):
        create_app()
    monkeypatch.delenv("PROM_PASSWORD")
    assert create_app()["prom"].auth.password == " sample "


def test_rotated_webhook_file_used_on_next_send(tmp_path, monkeypatch):
    from aiohttp import web

    from incidents.notify import WebhookChannel
    from test_gateway import serve

    path = tmp_path / "webhook"
    monkeypatch.setenv("TEST_WEBHOOK_FILE", str(path))

    async def run():
        seen = []

        async def hook(request):
            seen.append(request.path)
            return web.Response()

        receiver = web.Application()
        receiver.router.add_post("/{route}", hook)
        async with serve(receiver) as url:
            path.write_text(url + "/first\n", encoding="utf-8")
            channel = WebhookChannel("TEST_WEBHOOK")
            await channel.send("subject", "message", None)
            replacement = path.with_suffix(".new")
            replacement.write_text(url + "/second\n", encoding="utf-8")
            replacement.replace(path)
            await channel.send("subject", "message", None)
        assert seen == ["/first", "/second"]
    asyncio.run(run())
