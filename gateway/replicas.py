"""Send each request to the least busy vLLM replica, and skip a replica that refuses connections."""
from asyncio import gather
from contextlib import asynccontextmanager
from time import monotonic
from urllib.parse import urlsplit

import aiohttp
from prometheus_client import Counter, Gauge

COOLDOWN_SECONDS = 10
CONNECT_SECONDS = 5
HEALTH_SECONDS = 5
KEEPALIVE_SECONDS = 3  # vLLM closes an idle connection after 5 s. A request sent at that moment is lost and cannot be repeated.


def replica_urls(data):
    """Return the configured upstream URLs. Exactly one of upstream_url and upstream_urls is allowed."""
    if ("upstream_url" in data) == ("upstream_urls" in data):
        raise ValueError("Set exactly one of upstream_url and upstream_urls")
    urls = data.get("upstream_urls", [data.get("upstream_url")])
    if not isinstance(urls, list) or not urls or not all(isinstance(url, str) for url in urls):
        raise ValueError("upstream_urls must be a nonempty list of URLs")
    urls = tuple(url.rstrip("/") for url in urls)
    names = [urlsplit(url).netloc for url in urls]
    if not all(names) or len(set(names)) != len(names):
        raise ValueError("Each upstream URL needs its own host and port")
    return urls


class Replica:
    def __init__(self, url):
        self.url, self.name = url, urlsplit(url).netloc
        self.inflight, self.down_until, self.last_used = 0, 0.0, 0


class Replicas:
    def __init__(self, urls, registry):
        self.items = [Replica(url) for url in urls]
        self.turn = 0
        self.requests = Counter("gateway_replica_requests_total", "Requests sent to each upstream replica",
                                ("replica", "outcome"), registry=registry)
        self.inflight = Gauge("gateway_replica_inflight", "Requests in flight on each upstream replica",
                              ("replica",), registry=registry)
        self.up = Gauge("gateway_replica_up", "0 while a replica is skipped after refusing a connection",
                        ("replica",), registry=registry)
        for item in self.items:
            self.inflight.labels(item.name).set_function(lambda item=item: item.inflight)
            self.up.labels(item.name).set_function(lambda item=item: float(item.down_until <= monotonic()))
            for outcome in ("accepted", "http_error", "refused", "failed"):
                self.requests.labels(item.name, outcome)

    def pick(self, tried):
        """Least in flight, then least recently used. A replica that is cooling down is the last resort."""
        now = monotonic()
        item = min((item for item in self.items if item not in tried),
                   key=lambda item: (max(item.down_until - now, 0), item.inflight, item.last_used))
        self.turn += 1
        item.last_used = self.turn
        return item

    @asynccontextmanager
    async def post(self, session, path, body, headers_for):
        """Yield (replica, response). Only a refused connection moves on to another replica: once a request may have
        reached vLLM, repeating it could run the same generation twice."""
        tried = []
        while True:
            item = self.pick(tried)
            item.inflight += 1
            outcome, connected = "failed", False
            url = item.url + path
            try:
                async with session.post(url, json=body, headers=headers_for(url), allow_redirects=False) as response:
                    connected, item.down_until = True, 0.0
                    yield item, response
                    outcome = "accepted" if 200 <= response.status < 300 else "http_error"
                return
            except (aiohttp.ClientConnectorError, aiohttp.ServerTimeoutError):  # Raised by the connection attempt only.
                if connected:
                    raise
                outcome = "refused"
                item.down_until = monotonic() + COOLDOWN_SECONDS
                tried.append(item)
                if len(tried) == len(self.items):
                    raise
            finally:
                item.inflight -= 1
                self.requests.labels(item.name, outcome).inc()

    async def healthy(self, session):
        """Probe every replica. The Gateway is healthy while at least one answers."""
        async def probe(item):
            try:
                async with session.get(item.url + "/health", allow_redirects=False,
                                       timeout=aiohttp.ClientTimeout(total=HEALTH_SECONDS)) as response:
                    passed = 200 <= response.status < 300
            except (aiohttp.ClientError, TimeoutError):
                passed = False
            item.down_until = 0.0 if passed else monotonic() + COOLDOWN_SECONDS
            return passed
        return any(await gather(*(probe(item) for item in self.items)))
