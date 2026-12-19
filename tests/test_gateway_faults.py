import asyncio, json, tempfile, unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from aiohttp import ClientError, web
from gateway.app import Config, Gateway

def gw(tmp, t=2.0):
    g = Gateway(Config("http://127.0.0.1:9999", 8001, t, Path(tmp)/"r.jsonl", {"ttft":(0.5,),"itl":(0.5,),"e2e":(1.0,)}, auth="off"))
    g.log = g.config.log_path.open("a", encoding="utf-8")
    g.session = MagicMock()
    return g

def req(body=None, exc=None):
    r = MagicMock(); r.path = "/v1/chat/completions"; r.headers = {}
    r.json = AsyncMock(side_effect=exc or (json.JSONDecodeError("b", "", 0) if body == "BAD" else None), return_value=None if (exc or body == "BAD") else body)
    return r

class GatewayFaultTests(unittest.TestCase):
    def test_faults(self):
        async def run():
            with tempfile.TemporaryDirectory() as tmp:
                g = gw(tmp, 0.01)
                try:
                    for b in ("BAD", [1], {"stream": "no"}, {"stream_options": []}):
                        self.assertEqual((await g.proxy(req(b))).status, 400)
                    self.assertEqual((await g.proxy(req(exc=web.HTTPRequestEntityTooLarge(max_size=1, actual_size=2)))).status, 413)
                    for exc, code in [(asyncio.TimeoutError(), 504), (ClientError("x"), 502)]:
                        cm = MagicMock(); cm.__aenter__ = AsyncMock(side_effect=exc); cm.__aexit__ = AsyncMock(return_value=False)
                        g.session.post = MagicMock(return_value=cm)
                        self.assertEqual((await g.proxy(req({"model": "m"}))).status, code)
                    ur = MagicMock(); ur.status = 429; ur.headers = {}; ur.read = AsyncMock(return_value=b"err")
                    cm4 = MagicMock(); cm4.__aenter__ = AsyncMock(return_value=ur); cm4.__aexit__ = AsyncMock(return_value=False)
                    g.session.post = MagicMock(return_value=cm4)
                    self.assertEqual((await g.proxy(req({"model": "m"}))).status, 429)
                    self.assertEqual(g.inflight.labels("default")._value.get(), 0.0)
                finally:
                    g.log.close()
                rows = [json.loads(x) for x in (Path(tmp)/"r.jsonl").read_text(encoding="utf-8").splitlines()]
                self.assertEqual([x["http_code"] for x in rows], [400, 400, 400, 400, 413, 504, 502, 429])
        asyncio.run(run())

if __name__ == "__main__":
    unittest.main()
