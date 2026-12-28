"""Clients inside the cluster: python load.py URL[,URL...] KEY WORKERS SECONDS TOKENS. Prints what they got, as JSON.

A client tries again only if it got no connection. With several addresses it then goes to the next one and stays there; the
clients start evenly spread. SECONDS 0 means one request for each worker.
"""
import asyncio
from collections import Counter
import json
import sys
from time import monotonic

import aiohttp

RESULTS = Counter()


async def ask(session, urls, key, tokens):
    timeout = aiohttp.ClientTimeout(total=tokens / 100 + 10, sock_connect=2)
    for _ in range(10):
        try:
            async with session.post(urls[0] + "/v1/completions", headers={"Authorization": f"Bearer {key}"}, timeout=timeout,
                                    json={"prompt": "x", "max_tokens": tokens, "stream": True}) as reply:
                body = await reply.read()
                return ("ok" if b"[DONE]" in body else "cut_off") if reply.status == 200 else str(reply.status)
        except (aiohttp.ClientConnectorError, aiohttp.ConnectionTimeoutError):
            RESULTS["no_connection_then_retried"] += 1
            urls.append(urls.pop(0))
            await asyncio.sleep(0.2)
        except (aiohttp.ClientError, ConnectionError, TimeoutError):
            return "cut_off"
    return "gave_up"


async def main(addresses, key, workers, seconds, tokens):
    longest = 0.0

    async def worker(number):
        nonlocal longest
        urls = addresses.split(",")
        urls = urls[number % len(urls):] + urls[:number % len(urls)]
        while True:
            began = monotonic()
            RESULTS[await ask(session, urls, key, tokens)] += 1
            longest = max(longest, monotonic() - began)
            if monotonic() >= end:
                return
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=0)) as session:
        end = monotonic() + seconds
        await asyncio.gather(*(worker(number) for number in range(workers)))
    print(json.dumps({**RESULTS, "longest_s": round(longest, 1)}))


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2], *map(int, sys.argv[3:])))
