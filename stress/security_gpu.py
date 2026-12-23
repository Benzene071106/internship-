"""Two security claims of the Gateway on real vLLM. They are about behaviour, not speed, so a shared GPU is enough.

    python -m stress.security_gpu --out ~/sweeps/functional-security-<commit>   # 90,000 MiB free, about 10 minutes
    python -m stress.security_gpu --rehearse --out /tmp/functional-security     # a stand-in for vLLM

1. Prefix cache: a tenant's repeated prompt hits the cache, the same prompt of another tenant does not, even with a chosen salt.
2. A client that hangs up is still charged: the log has at least the tokens the client saw, and no more than vLLM made.

It starts and stops its own vLLM and Gateway only. It refuses if J7 or another queue of ours could start on the GPU now.
"""
import argparse
import asyncio
from hashlib import sha256
import json
import os
from pathlib import Path
import random
import re
from secrets import token_urlsafe
import signal
import subprocess
import sys

import aiohttp
import yaml

from b200.functional_mode import settings as functional_settings, usable_seconds
from b200.night_queue import MODEL
from gateway.app import create_app, load_config
from stress.gateway_stress import ROOT
from stress.mock_vllm import serve
from stress.scorecard_gpu import START_S, Vllm, gate

PROMPT, CUT_AFTER, LONGEST = 1024, 40, 1500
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
    (out / "policy.yaml").write_text(yaml.safe_dump({"daily_token_budget": {"alpha": 10 ** 6}}), encoding="utf-8")
    vllm = Vllm(server, launcher, env)
    try:
        print("starting vLLM, this can take several minutes", flush=True)
        await vllm.start()
        config = yaml.safe_load((ROOT / "configs/gateway.yaml").read_text(encoding="utf-8"))
        config.update(auth="required", upstream_url=f"http://{vllm.address}", log_path=str(log), policy_path="policy.yaml",
                      slos_path=str(ROOT / "configs/slos.yaml"),
                      tenants=[{"name": tenant, "keys": [{"id": "k", "sha256": sha256(key.encode()).hexdigest()}]}
                               for tenant, key in keys.items()])
        (out / "gateway.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
        async with serve(create_app(load_config(out / "gateway.yaml"))) as base, aiohttp.ClientSession() as client:
            results = await checks(client, vllm, base, keys, log)
    finally:
        await vllm.stop()
    passed = all(row["passed"] for row in results)
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    (out / "security.json").write_text(json.dumps({"passed": passed, "rehearsal": args.rehearse, "commit": commit, "gpu_before": before,
                                                   "checks": results}, indent=1) + "\n", encoding="utf-8")
    print(("ALL PASSED" if passed else "FAILED") + (" (rehearsal, says nothing about vLLM)" if args.rehearse else ""))
    return 0 if passed else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--rehearse", action="store_true", help="use a stand-in for vLLM and the GPU")
    sys.exit(asyncio.run(main(parser.parse_args())))
