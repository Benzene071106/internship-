import asyncio
from pathlib import Path
import re

import aiohttp

from console.server import create_app
from tests.test_gateway import serve

STATIC = Path(__file__).resolve().parents[1] / "console" / "static"


def test_console_calls_use_one_session_helper():
    dashboard = (STATIC / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"\bfetch\s*\(", dashboard)
    for path in ("state", "twin/curves", "twin/whatif", "twin/blame", "studio", "studio/compare"):
        assert f'consoleRequest("/api/{path}' in dashboard
    signin = (STATIC / "login.html").read_text(encoding="utf-8")
    helper = (STATIC / "session.js").read_text(encoding="utf-8")
    assert len(re.findall(r"\bfetch\s*\(", signin + helper)) == 1
    assert 'consoleRequest("/login"' in helper
    assert 'credentials: "same-origin"' in helper
    assert "X-CSRF-Token" in helper
    assert not re.search(r"localStorage|sessionStorage", dashboard + signin + helper)
    assert "/login" in dashboard


def test_public_sign_in_does_not_expose_dashboard():
    async def run():
        async with serve(create_app()) as url, aiohttp.ClientSession() as client:
            async with client.get(url + "/login") as reply:
                assert reply.status == 200
                html = await reply.text()
                assert '<input id="console-key" type="password"' in html
                assert 'consoleRequest("/login"' in html
                assert reply.headers["Cache-Control"] == "no-store"
                assert 'id="heropills"' not in html
            for path in ("/", "/api/state", "/static/session.js"):
                async with client.get(url + path) as reply:
                    assert reply.status == 401
    asyncio.run(run())
