"""Does the Gateway's late warning work on real vLLM, and does refusing late requests help anyone?

Plan, predictions and pass marks: docs/evidence/late_probe_prereg.md. Every burst is sent twice with the same texts at the same
times: through a Gateway that only writes down the expected wait, and through one that refuses what it expects to be late.

    python scripts/late_probe.py --plan                   # the predictions
    python scripts/late_probe.py --rehearse --out DIR     # against a stand-in for vLLM, about two minutes
    python -m scripts.late_probe --base URL --model NAME --pid PID --vllm-log FILE --out DIR    # the real run on the DGX
    python scripts/late_probe.py --score DIR              # once

A stopped measurement goes on with the missing bursts if --resume is added.
"""
import argparse
import asyncio
from contextlib import AsyncExitStack
import json
import os
from pathlib import Path
import pydoc_data.topics
import random
import re
import sys
from time import perf_counter

import aiohttp
import numpy as np
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from enginesim import Engine  # noqa: E402
from forecast import burst  # noqa: E402
from forecast.burst_log import outcomes  # noqa: E402
from forecast.trouble import interruptible  # noqa: E402
from gateway.late import SECONDS_PER_TOKEN, TARGET_S, LateWarning  # noqa: E402
from scripts import probe_client as client  # noqa: E402
from scripts.gpu_parts import missing, part, require_idle_gpu  # noqa: E402
from scripts.late_sim import replay  # noqa: E402
from stress.mock_vllm import loopback  # noqa: E402

# (requests, seconds, smallest prompt, largest prompt, output). Sizes are characters / 4, so real prompts differ a little.
KINDS = {
    "many chats": (600, 2, 300, 300, 128),
    "long prompts": (70, 2, 2800, 2800, 64),
    "mixed sizes": (260, 3, 50, 2800, 128),
    "just too many": (300, 2, 300, 300, 128),
    "small burst": (100, 2, 300, 300, 128),   # everybody is in time: nobody may be refused
}
SEEDS = (1, 2, 3)
ARMS = ("observe", "refuse")
CHAT, CHAT_RATE, SECONDS, BURST_AT = (300, 128), 5, 25, 5
GAIN, HARMLESS, FAILED = 1.10, 0.01, 0.01
SERVER = Engine()  # as the runner starts it: max_num_seqs 2048
REAL = 4 / 4.56  # this text has about 4.56 characters per token (cl100k, a tokenizer close to Qwen's), the Gateway assumes 4
CHECK = 300  # prompt of the single request after every burst
TEXT = re.sub(r"\s+", " ", " ".join(text for _, text in sorted(pydoc_data.topics.topics.items())))  # English that every Python has


def trial(kind, seed):
    """Rows of (time, prompt, output, group): ordinary chats all the time, and one burst."""
    count, seconds, low, high, output = KINDS[kind]
    rng = random.Random(f"{kind} {seed}")
    rows = [(at, *CHAT, "chats") for at in client.arrivals(CHAT_RATE, SECONDS, seed)]
    rows += [(BURST_AT + rng.random() * seconds, round(low * (high / low) ** rng.random()), output, "burst") for _ in range(count)]
    return sorted(rows)


def schedule(kinds=tuple(KINDS), seeds=SEEDS):
    """Both arms of a burst follow each other, and take turns in going first."""
    pairs = [(kind, seed) for seed in seeds for kind in kinds]
    random.Random(71).shuffle(pairs)
    return [(kind, seed, arm) for i, (kind, seed) in enumerate(pairs) for arm in (ARMS if i % 2 == 0 else ARMS[::-1])]


def predict(kind, engine=SERVER, seeds=SEEDS, real=REAL):
    parts, observed, refused, helped = [], [], 0, 0
    for seed in seeds:
        rows = trial(kind, seed)
        arrival, counted = (np.array(column, float) for column in ([r[0] for r in rows], [r[1] for r in rows]))
        ttft = np.array(replay(rows, None, engine, real)[0])
        parts.append(burst.score((arrival, ttft, None), burst.unread(arrival, ttft, counted) * SECONDS_PER_TOKEN > TARGET_S, TARGET_S))
        served, no = replay(rows, LateWarning(refuse=True), engine, real)
        observed += list(ttft)
        refused, helped = refused + no, helped + sum(t <= TARGET_S for t in served)
    return {"kind": kind, **burst.total(parts), "requests": len(observed), "refused": refused,
            "in_time_observe": int(sum(t <= TARGET_S for t in observed)), "in_time_refuse": helped}


def score(logs, plan):
    """`logs`: arm -> rows of its Gateway's request log. Groups are `<kind>|<seed>` and `check|<kind>|<seed>`."""
    found, unclean, failed, total = {}, [], 0, 0
    for kind, seed, arm in plan:
        rows = [row for row in logs[arm] if row["group"] == f"{kind}|{seed}"]
        check = [row for row in logs[arm] if row["group"] == f"check|{kind}|{seed}"]
        if len(rows) != len(trial(kind, seed)) or len(check) != 1:
            raise ValueError(f"requests are missing in {kind}, seed {seed}, {arm}: nothing is scored")
        # The check is sent alone after the burst. Expecting more than its own prompt means that the count was not given back.
        if check[0]["expected_wait_s"] > CHECK * SECONDS_PER_TOKEN * 1.001:
            unclean.append(f"{kind}|{seed}|{arm}")
        failed += sum(row["status"] != "ok" and not row.get("refused_late") for row in rows)
        total += len(rows)
        found[kind, seed, arm] = rows

    def scored(kinds):
        parts = []
        for (kind, _, arm), rows in found.items():
            if arm == "observe" and kind in kinds:
                arrival, ttft, wait, _ = outcomes(rows, TARGET_S)
                parts.append(burst.score((arrival, ttft, None), wait > TARGET_S, TARGET_S))
        return burst.total(parts)

    def count(kind, arm, test):
        return sum(test(row) for (k, _, a), rows in found.items() if (k, a) == (kind, arm) for row in rows)

    def in_time(row):
        return row["ttft_s"] is not None and row["ttft_s"] <= TARGET_S

    kinds = {kind for kind, _, _ in plan}
    table = [{"kind": kind, **scored({kind}), "requests": count(kind, "observe", lambda _: True),
              "refused": count(kind, "refuse", lambda row: row.get("refused_late", False)),
              "in_time_observe": count(kind, "observe", in_time), "in_time_refuse": count(kind, "refuse", in_time)}
             for kind in KINDS if kind in kinds]
    flags = scored(kinds)
    judged = [row for row in table if row["kind"] != "small burst"]
    before, after = (sum(row[key] for row in judged) for key in ("in_time_observe", "in_time_refuse"))
    harmless = [row for row in table if row["kind"] == "small burst"]
    warning = ("NO VERDICT" if flags["slow"] < burst.MIN_SLOW else
               "PASS" if (flags["right"] or 0) >= burst.RIGHT and flags["found"] >= burst.FOUND
               and flags["caught"] >= burst.BURSTS * flags["bursts"] and not unclean else "FAIL")
    refusing = "PASS" if (after >= GAIN * before and all(row["refused"] <= HARMLESS * row["requests"] for row in harmless)) else "FAIL"
    if failed > FAILED * total:
        warning = refusing = "INVALID"
    real = [row["prompt_tokens"] for (_, _, arm), rows in found.items() if arm == "observe" for row in rows]
    estimated = sum(row[1] for kind, seed, arm in plan if arm == "observe" for row in trial(kind, seed))
    return {"warning": warning, "refusing": refusing, "flags": flags, "in_time": {"observe": before, "refuse": after},
            "count_not_given_back": unclean, "failed": failed, "requests": total,
            "estimated_to_real_prompt_tokens": estimated / sum(real) if all(real) else None,
            "table": table}


async def gateway(stack, http, arm, base, out):
    from stress.scorecard_gpu import Program
    settings = yaml.safe_load((ROOT / "configs/gateway.yaml").read_text(encoding="utf-8"))
    settings.pop("policy_path", None)
    settings.update(auth="off", upstream_url=base, group_limits={}, slos_path=str(ROOT / "configs/slos.yaml"),
                    log_path=str(out / f"{arm}.jsonl"), late_warning={"refuse": arm == "refuse"})
    program = Program(f"gateway-{arm}", out, lambda _: (sys.executable, "-m", "gateway", "--config", out / f"gateway-{arm}.yaml"), {})
    settings["port"] = program.port
    (out / f"gateway-{arm}.yaml").write_text(yaml.safe_dump(settings), encoding="utf-8")
    await program.start()
    stack.push_async_callback(program.stop)
    for _ in range(100):
        try:
            async with http.get(f"http://{program.address}/metrics"):
                return f"http://{program.address}"
        except aiohttp.ClientError:
            await asyncio.sleep(0.2)
    raise RuntimeError("a Gateway did not start")


async def send(http, base, model, group, prompt, output, salt):
    body = {"model": model, "prompt": prompt, "max_tokens": output, "min_tokens": output, "ignore_eos": True, "temperature": 0.0,
            "stream": True, "cache_salt": salt}
    try:
        async with http.post(base + "/v1/completions", json=body, headers={"X-Group": group}) as reply:
            await reply.read()
    except aiohttp.ClientError:
        pass  # the Gateway's log says what happened


def folder_of(kind, seed):
    return f"{kind.replace(' ', '-')}-{seed}"


async def measure(base, model, out, plan, words, check_gpu=True):
    """The bursts that `out` does not have yet, each with both arms and its own two Gateways. `words(rng, size)` makes a prompt."""
    async def idle(http):
        if check_gpu:
            async with http.get(base + "/health") as reply:
                reply.raise_for_status()
            await require_idle_gpu()

    async def run(http, address, kind, seed, arm):
        rng, rows = random.Random(f"text {kind} {seed}"), trial(kind, seed)
        prompts, salt = [words(rng, row[1]) for row in rows], f"{os.getpid()} {kind} {seed} {arm}"
        zero = perf_counter() + 0.5

        async def one(row, prompt):
            await asyncio.sleep(max(0, zero + row[0] - perf_counter()))
            await send(http, address, model, f"{kind}|{seed}", prompt, row[2], salt)
        await asyncio.gather(*map(one, rows, prompts))
        await asyncio.sleep(1)
        await send(http, address, model, f"check|{kind}|{seed}", words(rng, CHECK), 16, salt)

    left = missing(out, dict.fromkeys(folder_of(kind, seed) for kind, seed, _ in plan))
    async with client.session() as http:
        await idle(http)
        for name in left:
            with part(out, name) as folder:
                async with AsyncExitStack() as stack:
                    bases = {arm: await gateway(stack, http, arm, base, folder) for arm in ARMS}
                    await asyncio.gather(*(send(http, bases[arm], model, "warm-up", words(random.Random(i), 300), 16, f"{os.getpid()}-{name}-{i}")
                                           for i, arm in enumerate(ARMS * 10)))
                    for number, (kind, seed, arm) in enumerate(plan, 1):
                        if folder_of(kind, seed) == name:
                            began = perf_counter()
                            await run(http, bases[arm], kind, seed, arm)
                            print(f"{number} of {len(plan)}: {kind}, seed {seed}, {arm}, {perf_counter() - began:.0f} s", flush=True)
                    await asyncio.sleep(1)
                await idle(http)  # A burst does not count if the server died in it or somebody else came.


def text(rng, size):
    start = rng.randrange(len(TEXT) - 4 * size)
    return TEXT[start:start + 4 * size]


def read(out):
    if not (out / "result.json").is_file():
        raise ValueError("the measurement is not complete: nothing is scored")
    plan = [tuple(entry) for entry in json.loads((out / "plan.json").read_text(encoding="utf-8"))]
    logs = {arm: [json.loads(line) for kind, seed, other in plan if other == arm
                  for line in (out / folder_of(kind, seed) / f"{arm}.jsonl").read_text(encoding="utf-8").splitlines()] for arm in ARMS}
    return score(logs, plan)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--plan", action="store_true")
    action.add_argument("--rehearse", action="store_true")
    action.add_argument("--base", type=loopback)
    action.add_argument("--score", type=Path)
    parser.add_argument("--model", default="Qwen/Qwen3-32B-FP8")
    parser.add_argument("--pid", type=int, help="not used here; the runner starts every test in the same way")
    parser.add_argument("--vllm-log", type=Path, help="not used here")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--resume", action="store_true", help="go on with the bursts that a stopped start did not finish")
    args = parser.parse_args(argv)
    if args.plan:
        print("| Burst | Requests | Late | Flags right | Late found | Refused | In time, observing | In time, refusing |\n"
              "|---|---:|---:|---:|---:|---:|---:|---:|")
        for kind in KINDS:
            row = predict(kind)
            right, found = ("-" if row[key] is None else f"{row[key]:.0%}" for key in ("right", "found"))
            print(f"| {kind} | {row['requests']} | {row['slow']} | {right} | {found} | {row['refused']} | "
                  f"{row['in_time_observe']} | {row['in_time_refuse']} |")
        return 0
    if args.score:
        print(json.dumps(read(args.score), indent=1))
        return 0
    if args.out is None:
        parser.error("--out is needed")
    out = args.out.resolve()
    if not args.resume and any(out.glob("*/times.json")):
        parser.error(f"{out} holds bursts of an earlier start: use --resume, or a new folder")
    out.mkdir(parents=True, exist_ok=True)
    plan = schedule(("many chats", "small burst"), (1,)) if args.rehearse else schedule()
    (out / "plan.json").write_text(json.dumps(plan) + "\n", encoding="utf-8")

    async def rehearse():
        async with client.stand_in(SERVER) as base:
            await measure(base, "stand-in", out, plan, client.tokens, check_gpu=False)
    asyncio.run(interruptible(rehearse() if args.rehearse else measure(args.base, args.model, out, plan, text)))
    # Only a mark that the measurement is complete: it is scored later, once.
    (out / "result.json").write_text(json.dumps({"source": "REHEARSAL, not a GPU" if args.rehearse else "vLLM", "complete": True}) + "\n",
                                     encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
