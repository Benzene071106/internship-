"""Security claims of the Gateway on real vLLM. They are about behaviour, not speed, so a shared GPU is enough.

    python -m stress.security_gpu --out ~/sweeps/functional-security-<commit>   # 90,000 MiB free, about 10 minutes
    python -m stress.security_gpu --rehearse --out /tmp/functional-security     # a stand-in for vLLM

1. Prefix cache: a tenant's repeated prompt hits the cache, the same prompt of another tenant does not, even with a chosen salt.
2. A client that hangs up is still charged: the log has at least the tokens the client saw, and no more than vLLM made.
3. Answer length: vLLM makes exactly as many tokens as the Gateway reserved, and a longer answer than allowed never reaches it.
4. Sign-in: a token of the identity provider (a local stand-in) is served, a forged one is not, and neither is a claimed priority.

It also prints how much time the Gateway adds. That number has no verdict, because others may use the GPU at the same time.

It starts and stops its own vLLM and Gateway only. It refuses if J7 or another queue of ours could start on the GPU now.
"""
import argparse
import asyncio
from contextlib import suppress
from hashlib import sha256
import json
import os
from pathlib import Path
import random
import re
from secrets import token_urlsafe
import signal
from statistics import median, quantiles
import subprocess
import sys
from time import perf_counter, time

import aiohttp
from aiohttp import web
import yaml

from b200.functional_mode import settings as functional_settings, usable_seconds
from b200.night_queue import MODEL
from gateway.app import create_app, load_config
from stress.gateway_stress import ROOT
from stress.mock_vllm import serve
from stress.scorecard_gpu import START_S, Vllm, gate

PROMPT, CUT_AFTER, LONGEST, ALLOWED = 1024, 40, 1500, 64
RUNNING = r"start_j7_shared|f1_clean_sweep|dgx_f3_coalitions|run_probe\.sh|night\.sh|stress\.scorecard_gpu|forecast\.j3"
WAITING = r"queue_j7|queue_open_loop"


def ours(pattern):
    return subprocess.run(["pgrep", "-af", pattern], capture_output=True, text=True).stdout.strip()


def refuse_a_clash(before):
    if busy := ours(RUNNING):
        raise SystemExit(f"another job of ours is running:\n{busy}")
    if before["memory_used_mib"] <= 954 and (queue := ours(WAITING)):
        raise SystemExit(f"the GPU is free and this queue is about to start, so it goes first:\n{queue}")


async def counters(client, vllm):
    async with client.get(f"http://{vllm.address}/metrics") as reply:
        text = await reply.text()

    def total(name):
        rows = re.findall(rf"(?m)^vllm:{name}(?:\{{[^}}]*\}})? (\S+)$", text)
        if not rows:
            raise RuntimeError(f"vLLM does not report {name}")
        return sum(map(float, rows))
    return {"asked": total("(?:gpu_)?prefix_cache_queries_total"), "hits": total("(?:gpu_)?prefix_cache_hits_total"),
            "made": total("generation_tokens_total"), "running": total("num_requests_running")}


async def settled(client, vllm):
    """Counters once nothing runs and two readings agree."""
    last = None
    for _ in range(60):
        now = await counters(client, vllm)
        if now == last and not now["running"]:
            return now
        last = now
        await asyncio.sleep(1)
    raise RuntimeError("vLLM did not become idle within a minute")


def signed_tokens():
    """The public key of an identity provider that exists only here, one token it signed, and one that somebody else signed."""
    from cryptography.hazmat.primitives.asymmetric import rsa
    import jwt
    good, rogue = (rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2))
    claims = {"iss": "https://idp.invalid", "aud": "ops-gateway", "team": "acme", "exp": time() + 3600}
    public = dict(jwt.algorithms.RSAAlgorithm.to_jwk(good.public_key(), as_dict=True), kid="k", alg="RS256")
    return public, *(jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k"}) for key in (good, rogue))


async def added_time(client, vllm, base, key, pairs):
    """Milliseconds until a one-token answer is complete, straight to vLLM and through the Gateway, taking turns."""
    took = {f"http://{vllm.address}": [], base: []}
    for turn in range(pairs):
        for target in sorted(took, reverse=turn % 2):
            start = perf_counter()
            async with client.post(target + "/v1/completions", headers={"Authorization": f"Bearer {key}"},
                                   json={"model": MODEL, "prompt": "Hello", "max_tokens": 1}) as reply:
                await reply.read()
                reply.raise_for_status()
            took[target].append((perf_counter() - start) * 1000)
    direct, gateway = took.values()
    return {"pairs": pairs, "median_ms": round(median(b - a for a, b in zip(direct, gateway)), 2),
            "p99_ms": round(quantiles(gateway, n=100)[98] - quantiles(direct, n=100)[98], 2)}


async def checks(client, vllm, base, keys, log):
    rng = random.Random()
    prompt = [rng.randrange(1000, 30000) for _ in range(PROMPT)]
    before, results = await settled(client, vllm), []

    def note(name, passed, **seen):
        results.append(dict(check=name, passed=bool(passed), **seen))
        print("PASS" if passed else "FAIL", name, seen, flush=True)

    def send(tenant, path, body):
        return client.post(base + path, headers={"Authorization": f"Bearer {keys[tenant]}"},
                           json={"model": MODEL, "temperature": 0, "ignore_eos": True, **body})

    alpha = sha256(json.dumps(["alpha", None]).encode()).hexdigest()
    for name, tenant, salt, hit in (("first use of a prompt misses the cache", "alpha", {}, False),
                                    ("the same tenant hits it", "alpha", {}, True),
                                    ("another tenant misses it", "beta", {}, False),
                                    ("another tenant that names the first one's salt misses it", "beta", {"cache_salt": alpha}, False)):
        async with send(tenant, "/v1/completions", {"prompt": prompt, "max_tokens": 4, **salt}) as reply:
            if reply.status != 200:
                raise RuntimeError(f"{reply.status}: {(await reply.text())[:300]}")
            await reply.read()
        after = await settled(client, vllm)
        asked, hits = (after[key] - before[key] for key in ("asked", "hits"))
        note(name, asked >= PROMPT and (hits >= PROMPT / 2 if hit else hits == 0), looked_up=asked, found=hits)
        before = after

    chat = {"messages": [{"role": "user", "content": "Write a long story about a lighthouse."}]}
    for name, path, body in (("one answer", "/v1/completions", {"prompt": prompt}),
                             ("two answers", "/v1/completions", {"prompt": prompt, "n": 2, "temperature": 1}),
                             ("a chat", "/v1/chat/completions", chat)):
        rows, seen = len(log.read_text(encoding="utf-8").splitlines()), {}
        async with send("alpha", path, {"max_tokens": LONGEST, "stream": True, **body}) as reply:
            if reply.status != 200:
                raise RuntimeError(f"{reply.status}: {(await reply.text())[:300]}")
            async for line in reply.content:
                if line.startswith(b"data: {"):
                    event = json.loads(line[6:])
                    for choice in event["choices"]:
                        seen[choice["index"]] = (event.get("usage") or {}).get("completion_tokens", 0)
                if sum(seen.values()) >= CUT_AFTER:
                    break
            reply.close()
        after = await settled(client, vllm)
        new = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()[rows:]]
        logged = new[0]["output_tokens"] if len(new) == 1 else None
        got, made = sum(seen.values()), after["made"] - before["made"]
        note(f"hanging up during {name} is charged, and vLLM stops", got >= CUT_AFTER and logged is not None and got <= logged <= made < LONGEST,
             client_saw=got, charged=logged, vllm_made=made)
        before = after

    text, short = "/v1/completions", prompt[:8]
    for name, tenant, path, body, status, expected in (
            ("a chat with two caps", "alpha", "/v1/chat/completions", {**chat, "max_tokens": 50, "max_completion_tokens": 12}, 200, 12),
            ("a completion with a chat's cap", "alpha", text, {"prompt": short, "max_tokens": 12, "max_completion_tokens": 1}, 200, 12),
            ("three prompts, two answers each", "alpha", text, {"prompt": [short] * 3, "n": 2, "max_tokens": 8, "temperature": 1}, 200, 48),
            ("a completion without a cap", "alpha", text, {"prompt": short}, 200, 16),
            ("a chat without a cap", "beta", "/v1/chat/completions", chat, 200, ALLOWED),
            ("too long a chat behind a small cap", "beta", "/v1/chat/completions", {**chat, "max_tokens": 1, "max_completion_tokens": 500}, 400, 0),
            ("too long a completion behind a small cap", "beta", text, {"prompt": short, "max_tokens": 500, "max_completion_tokens": 1}, 400, 0),
            ("a claimed priority", "alpha", text, {"prompt": short, "priority": -5}, 400, 0),
            ("a token of the identity provider", "signed", text, {"prompt": short, "max_tokens": 4}, 200, 4),
            ("a forged token", "forged", text, {"prompt": short, "max_tokens": 4}, 401, 0)):
        if tenant not in keys:
            note(name, False, problem="PyJWT or cryptography is not installed")
            continue
        async with send(tenant, path, body) as reply:
            await reply.read()
        after = await settled(client, vllm)
        logged = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])["output_tokens"] if reply.status == 200 else 0
        made = after["made"] - before["made"]
        note(name, reply.status == status and logged == made == expected, status=reply.status, charged=logged, vllm_made=made, expected=expected)
        before = after
    return results


async def main(args):
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    launcher, env, before = (sys.executable, "-m", "stress.fake_vllm"), {}, None
    if not args.rehearse:
        if "functional-" not in args.out.name:
            raise SystemExit("the name of --out must start with functional-")
        functional_settings(os.environ)
        if usable_seconds(10 ** 6) < START_S + 300:
            raise SystemExit("too late: functional runs must end by 17:30")
        launcher, env, before = ("bash", "b200/full_sweep.sh"), {"FUNCTIONAL": "1"}, gate(True)
        refuse_a_clash(before)
    out = args.out.resolve()
    server = out / "server" / "start-01"  # Functional mode insists on this layout.
    server.parent.mkdir(parents=True)
    keys, log = {tenant: token_urlsafe() for tenant in ("alpha", "beta")}, out / "requests.jsonl"
    log.touch()
    (out / "policy.yaml").write_text(yaml.safe_dump({"daily_token_budget": {"alpha": 10 ** 6}, "max_output_tokens": {"beta": ALLOWED}}), encoding="utf-8")
    vllm = Vllm(server, launcher, env)
    try:
        print("starting vLLM, this can take several minutes", flush=True)
        await vllm.start()
        config = yaml.safe_load((ROOT / "configs/gateway.yaml").read_text(encoding="utf-8"))
        config.update(auth="required", upstream_url=f"http://{vllm.address}", log_path=str(log), policy_path="policy.yaml",
                      slos_path=str(ROOT / "configs/slos.yaml"),
                      tenants=[{"name": tenant, "keys": [{"id": "k", "sha256": sha256(key.encode()).hexdigest()}]}
                               for tenant, key in keys.items()])
        provider, public = web.Application(), None
        with suppress(ImportError):  # Without PyJWT the Gateway refuses an oidc block, so the two token checks fail alone.
            public, keys["signed"], keys["forged"] = signed_tokens()

        async def public_keys(_):
            return web.json_response({"keys": [public]})
        provider.router.add_get("/keys", public_keys)
        async with serve(provider) as issuer, aiohttp.ClientSession() as client:
            if public:
                config["oidc"] = {"issuer": "https://idp.invalid", "audience": "ops-gateway", "jwks_uri": f"{issuer}/keys",
                                  "tenant_claim": "team", "tenants": {"acme": "alpha"}}
            (out / "gateway.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
            async with serve(create_app(load_config(out / "gateway.yaml"))) as base:
                results = await checks(client, vllm, base, keys, log)
                added = await added_time(client, vllm, base, keys["alpha"], 10 if args.rehearse else 300)
                print("time the Gateway adds, no verdict:", added, flush=True)
    finally:
        await vllm.stop()
    passed = all(row["passed"] for row in results)
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    (out / "security.json").write_text(json.dumps({"passed": passed, "rehearsal": args.rehearse, "commit": commit, "gpu_before": before,
                                                   "checks": results, "added_time": added}, indent=1) + "\n", encoding="utf-8")
    print(("ALL PASSED" if passed else "FAILED") + (" (rehearsal, says nothing about vLLM)" if args.rehearse else ""))
    return 0 if passed else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--rehearse", action="store_true", help="use a stand-in for vLLM and the GPU")
    sys.exit(asyncio.run(main(parser.parse_args())))
