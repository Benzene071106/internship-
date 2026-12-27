"""Synthetic probe: one tiny request through the Gateway every 30 s, so that a hang is noticed before a user hits it.

    python -m monitoring.probe --url http://127.0.0.1:8001 [--tenant probe] [--key-file FILE]

It sends the same fixed prompt, asks for one token and measures the time to it. The header X-Probe keeps these requests
out of the SLO figures. Every other alert on vLLM needs user traffic; this one works at night too.
"""
import argparse
import asyncio
from pathlib import Path
from time import perf_counter

import aiohttp
from aiohttp import web
from prometheus_client import CollectorRegistry, Counter, Gauge, generate_latest

from gateway.sse import Events, decode_event


class Probe:
    def __init__(self, url, tenant="probe", model=None, key_file=None, interval=30.0, timeout=10.0):
        self.url, self.key_file, self.interval, self.timeout = url.rstrip("/") + "/v1/completions", key_file, interval, timeout
        self.tenant = tenant
        self.body = {"prompt": "ping", "max_tokens": 1, "temperature": 0, "stream": True, **({"model": model} if model else {})}
        self.registry = CollectorRegistry()
        self.success = Gauge("synthetic_probe_success", "1 if the last probe got a token", registry=self.registry)
        self.ttft = Gauge("synthetic_probe_ttft_seconds", "Time to the first token of the last successful probe", registry=self.registry)
        self.results = Counter("synthetic_probe_requests_total", "Probes, by result", ["result"], registry=self.registry)

    async def once(self, session):
        """Send one request and return its result: "ok", or why it failed."""
        start = perf_counter()
        try:
            headers = {"X-Group": self.tenant, "X-Probe": "1"}
            if self.key_file:  # Read each time, so that a new key works without a restart.
                headers["Authorization"] = f"Bearer {Path(self.key_file).read_text(encoding='ascii').strip()}"
            async with session.post(self.url, json=self.body, headers=headers,
                                    timeout=aiohttp.ClientTimeout(total=self.timeout)) as reply:
                if reply.status != 200:
                    return f"http_{reply.status}"
                events = Events()
                async for chunk in reply.content.iter_any():
                    for data in events.feed(chunk):
                        # The one token may be a special one without text, so any choice counts.
                        if data != b"[DONE]" and decode_event(data).get("choices"):
                            self.ttft.set(perf_counter() - start)
                            return "ok"
                return "no_token"
        except TimeoutError:
            return "timeout"
        except aiohttp.ClientError:
            return "connection"
        except (OSError, ValueError):  # An unreadable key file, or an answer that is not a completion.
            return "invalid"

    async def run(self):
        async with aiohttp.ClientSession() as session:
            while True:
                started = perf_counter()
                result = await self.once(session)
                self.success.set(result == "ok")
                self.results.labels(result).inc()
                await asyncio.sleep(max(0.0, self.interval - (perf_counter() - started)))

    def app(self):
        async def metrics(_):
            return web.Response(body=generate_latest(self.registry), headers={"Content-Type": "text/plain; version=0.0.4"})

        async def background(_):
            task = asyncio.create_task(self.run())
            yield
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        app = web.Application()
        app.router.add_get("/metrics", metrics)
        app.cleanup_ctx.append(background)
        return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", required=True, help="address of the Gateway")
    parser.add_argument("--tenant", default="probe")
    parser.add_argument("--model")
    parser.add_argument("--key-file", help="file that holds the probe's own Gateway key, if the Gateway requires keys")
    parser.add_argument("--interval", type=float, default=30.0)
    parser.add_argument("--timeout", type=float, default=10.0)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9410)
    args = parser.parse_args()
    if not 0 < args.timeout <= args.interval:
        parser.error("the timeout must be positive and no longer than the interval")
    web.run_app(Probe(args.url, args.tenant, args.model, args.key_file, args.interval, args.timeout).app(),
                host=args.host, port=args.port, access_log=None)
