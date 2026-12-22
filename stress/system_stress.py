"""Combined stress: authentication, limits, faults and hang-ups together, with fair queueing off and on; then the Console.

    python -m stress.system_stress --out out/system_stress

The stand-in for vLLM reads one prompt at a time, so a burst makes a queue. It has no GPU, so the times say nothing about a DGX.
"""
import argparse
import asyncio
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import random
import re
from secrets import token_urlsafe
from tempfile import mkdtemp
from time import monotonic

import aiohttp
from aiohttp import web
import yaml

from console.server import Prometheus, create_app as console_app
from gateway.app import create_app, load_config
from stress.gateway_stress import ROOT, stats
from stress.mock_vllm import serve

TENANTS = ("quiet", "burst", "chaos", "budget", "rate", "narrow")
BUDGET, NARROW, RATE = 400, 3, 30
PROMPT, OUTPUT = 8, 8
FAULTS = ("", "", "500", "disconnect", "malformed", "no-done", "hang", "cancel", "cancel-early", "bad-json")


def upstream():
    reading = asyncio.Lock()

    async def generate(request):
        body = await request.json()
        fault = body.get("fault", "")
        if fault == "500":
            return web.json_response({"error": "injected"}, status=500)
        async with reading:
            await asyncio.sleep(len(body["prompt"]) * 1e-6)
        if fault == "hang":
            await asyncio.sleep(60)
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        for index in range(OUTPUT):
            await response.write(b'data: {"choices":[{"index":0,"text":"x"}],"usage":{"prompt_tokens":%d,"completion_tokens":%d}}\n\n'
                                 % (PROMPT, index + 1))
            if fault == "disconnect":
                request.transport.abort()
                return response
            if fault == "malformed":
                await response.write(b"data: nonsense\n\n")
            await asyncio.sleep(0.005)
        await response.write(b'data: {"choices":[],"usage":{"prompt_tokens":%d,"completion_tokens":%d}}\n\n' % (PROMPT, OUTPUT))
        if fault != "no-done":
            await response.write(b"data: [DONE]\n\n")
        return response

    app = web.Application()
    app.router.add_post("/v1/completions", generate)
    return app


async def send(client, base, key, chars=400, fault=""):
    """Return (outcome, seconds to the first byte)."""
    began = monotonic()
    body = {"model": "m", "prompt": "x" * chars, "max_tokens": OUTPUT, "stream": True, "fault": fault}
    content = {"data": b"{"} if fault == "bad-json" else {"json": body}
    timeout = aiohttp.ClientTimeout(total=0.02 if fault == "cancel-early" else 30)
    try:
        async with client.post(base + "/v1/completions", headers={"Authorization": f"Bearer {key}"}, timeout=timeout,
                               **content) as response:
            if response.status != 200:
                return str(response.status), None
            await response.content.readany()
            first = monotonic() - began
            if fault == "cancel":
                response.close()
                return "cancelled", first
            return ("ok" if b"[DONE]" in await response.read() else "cut"), first
    except (aiohttp.ClientError, TimeoutError) as error:
        return type(error).__name__, None


def gauges(text):
    rows = re.findall(r"(?m)^(gateway_(?:inflight|inflight_by_probe|replica_inflight|fair_queue_waiting))(?:\{[^}]*\})? (\S+)$", text)
    return {name: sum(float(value) for other, value in rows if other == name) for name in {name for name, _ in rows}}


async def gateway_run(out, fair):
    out.mkdir(parents=True)
    keys = {tenant: token_urlsafe() for tenant in TENANTS}
    (out / "policy.yaml").write_text(yaml.safe_dump({"daily_token_budget": {"budget": BUDGET}, "requests_per_minute": {"rate": RATE}}))
    config = yaml.safe_load((ROOT / "configs/gateway.yaml").read_text(encoding="utf-8"))
    async with serve(upstream()) as model:
        config.update(auth="required", upstream_url=model, timeout_s=3, log_path=str(out / "requests.jsonl"),
                      slos_path=str(ROOT / "configs/slos.yaml"), policy_path="policy.yaml", group_limits={"narrow": NARROW},
                      tenants=[{"name": tenant, "keys": [{"id": "k", "sha256": sha256(key.encode()).hexdigest()}]}
                               for tenant, key in keys.items()])
        if fair:
            config["fair_queue"] = {"max_pending_tokens": 16384}
        (out / "gateway.yaml").write_text(yaml.safe_dump(config))
        application = create_app(load_config(out / "gateway.yaml"))
        rng, results = random.Random(7), {tenant: [] for tenant in TENANTS}
        async with serve(application) as base, aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=0)) as client:
            async def one(tenant, delay=0.0, **kind):
                await asyncio.sleep(delay)
                results[tenant].append(await send(client, base, keys[tenant], **kind))

            await asyncio.gather(
                *(one("burst", chars=16000) for _ in range(150)),  # 4,000 tokens each, 16 ms to read: 2.4 s of queue
                *(one("quiet", 0.1 + 0.05 * index) for index in range(40)),
                *(one("chaos", rng.uniform(0, 3), fault=rng.choice(FAULTS)) for _ in range(300)),
                *(one("budget", rng.uniform(0, 2)) for _ in range(100)),
                *(one("rate", rng.uniform(0, 1)) for _ in range(60)),
                *(one("narrow") for _ in range(20)),
                *(one("chaos", rng.uniform(0, 3), chars=100_000, fault="cancel-early") for _ in range(50)))
            rejected = [(await send(client, base, "wrong-key"))[0] for _ in range(20)]
            for _ in range(50):
                async with client.get(base + "/metrics") as response:
                    left = gauges(await response.text())
                if not any(left.values()):
                    break
                await asyncio.sleep(0.1)
            after = [(await send(client, base, keys["quiet"]))[0] for _ in range(5)]
    rows = [json.loads(line) for line in (out / "requests.jsonl").read_text(encoding="utf-8").splitlines()]
    used = sum((row["prompt_tokens"] or 0) + (row["output_tokens"] or 0) for row in rows if row["group"] == "budget")
    outcomes = {tenant: dict(Counter(outcome for outcome, _ in results[tenant])) for tenant in TENANTS}
    checks = {
        "nothing left in flight or waiting": not any(left.values()),
        "serves normally afterwards": after == ["ok"] * 5,
        "wrong key refused": rejected == ["401"] * 20,
        "every ordinary request answered": set(outcomes["quiet"]) == {"ok"} and set(outcomes["burst"]) == {"ok"},
        "daily budget held": outcomes["budget"].get("429", 0) > 0 and used <= BUDGET + 100 * PROMPT // 4,
        "minute limit held": RATE <= outcomes["rate"].get("ok", 0) <= RATE + 3,
        "in-flight limit held": outcomes["narrow"] == {"ok": NARROW, "429": 20 - NARROW},
        "no key in the log": not any(key in (out / "requests.jsonl").read_text() for key in keys.values()),
    }
    first = {tenant: stats([value for outcome, value in results[tenant] if outcome == "ok"])["p95"] for tenant in ("quiet", "burst")}
    return {"checks": checks, "outcomes": outcomes, "budget_tokens": used, "first_byte_p95_ms": first, "left": left}


async def console_run(out):
    """Hundreds of readers while Prometheus is healthy, sends NaN, hangs, sends rubbish, and is gone."""
    mode, queries = "ok", 0

    async def query(request):
        nonlocal queries
        queries += 1
        if mode == "hang":
            await asyncio.sleep(60)
        if mode == "rubbish":
            return web.Response(text="<html>")
        value = "NaN" if mode == "nan" else "1"
        row = {"metric": {"group": "alpha", "job": "gateway", "alertname": "A"}}
        row |= {"values": [[1, value], [2, value]]} if request.path.endswith("range") else {"value": [1, value]}
        return web.json_response({"status": "success", "data": {"result": [row]}})

    prometheus = web.Application()
    prometheus.router.add_route("*", "/api/v1/{name}", query)
    keys = {"operator": token_urlsafe(), "alpha": token_urlsafe()}
    (out / "console-keys").write_text("".join(f"operator {'-' if name == 'operator' else name} {sha256(key.encode()).hexdigest()}\n"
                                              for name, key in keys.items()))
    os.environ["OPS_CONSOLE_KEYS_FILE"] = str(out / "console-keys")
    checks, slowest = {}, 0.0

    def strict(_):
        raise ValueError("a browser cannot read NaN")

    async with serve(prometheus) as upstream_url, aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=0)) as client:
        async def read(base, name):
            nonlocal slowest
            began = monotonic()
            async with client.get(base + "/api/state", headers={"Authorization": f"Bearer {keys[name]}"}) as response:
                try:
                    data = json.loads(await response.text(), parse_constant=strict)
                except ValueError:
                    return "unreadable"
                slowest = max(slowest, monotonic() - began)
                return "reachable" if data["reachable"] else "unreachable"

        for mode, wanted in (("ok", "reachable"), ("nan", "reachable"), ("rubbish", "unreachable"), ("gone", "unreachable"),
                             ("hang", "unreachable")):
            queries = 0
            target = "http://127.0.0.1:9" if mode == "gone" else upstream_url
            async with serve(console_app(Prometheus(target))) as base:
                seen = await asyncio.gather(*(read(base, name) for name in keys for _ in range(100)))
                async with client.get(base + "/api/state") as response:
                    refused = response.status == 401
            checks[f"Prometheus {mode}"] = set(seen) == {wanted} and refused and queries < 100
    return {"checks": checks, "slowest_s": round(slowest, 1)}


async def main(out):
    out.mkdir(parents=True, exist_ok=True)
    work = Path(mkdtemp(dir=out))
    result = {"fair queue off": await gateway_run(work / "off", False), "fair queue on": await gateway_run(work / "on", True),
              "console": await console_run(work)}
    failed = [f"{part}: {name}" for part, data in result.items() for name, passed in data["checks"].items() if not passed]
    print(json.dumps({**result, "failed": failed}, indent=1))
    return int(bool(failed))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True)
    raise SystemExit(asyncio.run(main(parser.parse_args().out)))
