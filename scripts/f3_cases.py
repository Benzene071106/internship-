"""J6: known-answer cases for F3 v4 (docs/evidence/f3_v4_prereg.md).

run       measure every case through the gateway, on a real vLLM or on the CPU mock
score     compare F3's answers with what removing each tenant really did
rehearse  the same scoring with a simulated server whose speed F3 does not know. MODELED, never a DGX result
"""
import argparse
import asyncio
from dataclasses import dataclass, replace
from itertools import combinations
import json
import os
from pathlib import Path
from random import Random
import signal
from statistics import median
import sys
from time import perf_counter
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from enginesim import Engine, Request, quantile, simulate
from twinloop.f3_blame import interference
from twinloop.f3_incident import CONSTANTS, Logged, decide, explain

VICTIM, TARGET_S, SPAN_S, REPEATS = "AIML", 3.0, 2.0, 3
SERVER = Engine(max_num_seqs=512, kv_tokens=477_504)
PREFIX_TOKENS = 30  # "request <32 hex digits> " in front of the repeated words
PAUSE_AT_S, PAUSE_S = 0.5, 8.0
MIN_CASES, MIN_RIGHT = 20, 0.95


@dataclass(frozen=True)
class Load:
    rate: int      # requests per second for SPAN_S
    words: int
    output: int
    start: float = 0.0


@dataclass(frozen=True)
class Case:
    name: str
    loads: dict
    pause: bool = False


CHAT, SMALL, TICK = Load(20, 256, 128), Load(10, 256, 128), Load(100, 16, 8)
LATE = Load(60, 3000, 16, 2.1)  # the most tokens of all, but it comes after the victim's last request


def cases():
    out = []
    for i, rate in enumerate((180, 240, 320, 420)):          # many ordinary requests
        a, b = ("CSE", "OPS")[i % 2], ("OPS", "CSE")[i % 2]
        out.append(Case(f"flood-{rate}", {VICTIM: CHAT, a: Load(rate, 256, 128), b: SMALL}))
    for i, (rate, words) in enumerate(((20, 3000), (30, 2500), (45, 2000), (30, 3400))):  # few long prompts, busy bystander
        a, b = ("CSE", "OPS")[i % 2], ("OPS", "CSE")[i % 2]
        out.append(Case(f"long-prompts-{rate}x{words}", {VICTIM: CHAT, a: Load(rate, words, 32), b: TICK}))
    for i, (rate, output) in enumerate(((300, 400), (350, 600), (400, 500), (450, 300))):  # long answers hold every slot
        a, b = ("CSE", "OPS")[i % 2], ("OPS", "CSE")[i % 2]
        out.append(Case(f"slots-{rate}x{output}", {VICTIM: CHAT, a: Load(rate, 16, output), b: LATE}))
    for i, (rate, words) in enumerate(((200, 256), (300, 256), (40, 2500), (60, 2000))):   # the victim did it itself
        out.append(Case(f"self-{rate}x{words}", {VICTIM: Load(rate, words, 128), "CSE": SMALL,
                                                 "OPS": LATE if i % 2 else TICK}))
    for i, rate in enumerate((80, 110, 140, 170)):                                        # victim and culprit both busy
        a, b = ("CSE", "OPS")[i % 2], ("OPS", "CSE")[i % 2]
        out.append(Case(f"mixed-{rate}", {VICTIM: Load(60, 256, 128), a: Load(rate, 256, 128), b: SMALL}))
    for i, rate in enumerate((5, 10, 15, 20)):                                            # nothing is wrong
        out.append(Case(f"calm-{rate}", {VICTIM: Load(rate, 256, 128), "CSE": SMALL, "OPS": Load(5 + i, 128, 64)}))
    for i, rate in enumerate((5, 10, 15, 20)):                                            # the server stops for a while
        out.append(Case(f"pause-{rate}", {VICTIM: Load(rate, 256, 128), "CSE": SMALL, "OPS": Load(5 + i, 128, 64)}, True))
    return out


def subsets(case):
    """Everything F3's answer about the victim depends on: the victim with every subset of the others."""
    if case.pause:
        return [tuple(case.loads)]
    others = [t for t in case.loads if t != VICTIM]
    return [(VICTIM, *c) for n in range(len(others) + 1) for c in combinations(others, n)]


def arrivals(case, subset):
    return sorted(((t, case.loads[t].start + i / case.loads[t].rate) for t in subset for i in range(int(SPAN_S * case.loads[t].rate))),
                  key=lambda a: (a[1], a[0]))


def truth(case, p95):
    """The answer from measurements only. p95: {frozenset(subset): victim TTFT p95}."""
    everyone = p95[frozenset(case.loads)]
    if case.pause:
        return ("NON_LOAD" if everyone > TARGET_S else "INVALID"), None
    if everyone <= TARGET_S:
        return "OK", None
    # `interference` needs every tenant's p95; only the victim's row is read.
    table = lambda subset: {t: p95.get(frozenset(subset), 0.0) for t in subset}
    rises = interference(case.loads, table, dict.fromkeys(case.loads, TARGET_S))["rise_s"][VICTIM]
    parts = {VICTIM: p95[frozenset({VICTIM})], **rises}
    return decide(parts, VICTIM), parts


def rival(rows, weight):
    """A simple rule to beat: blame whoever sent the most."""
    seen = quantile([r.ttft for r in rows if r.tenant == VICTIM], 0.95)
    if seen <= TARGET_S:
        return "OK"
    totals = {}
    for r in rows:
        totals[r.tenant] = totals.get(r.tenant, 0) + weight(r)
    top = max(totals, key=totals.get)
    return "SELF" if top == VICTIM else top


def judge(measured, engine=SERVER):
    """measured: {case name: {"p95": {frozenset: seconds}, "log": [Logged]}}. The log is one run with every tenant."""
    rows = []
    for case in cases():
        got = measured[case.name]
        expected, parts = truth(case, got["p95"])
        found = explain(got["log"], dict.fromkeys(case.loads, TARGET_S), engine)["victims"][VICTIM]
        row = {"case": case.name, "truth": expected, "f3": found["answer"],
               "most_requests": rival(got["log"], lambda r: 1), "most_tokens": rival(got["log"], lambda r: r.prompt + r.output)}
        if parts and expected in case.loads:
            row["rise_ratio"] = found["rise_s"][expected] / parts[expected]
        rows.append(row)
    scored = [r for r in rows if r["truth"] not in ("UNSURE", "INVALID")]
    right = {who: sum(r[who] == r["truth"] for r in scored) for who in ("f3", "most_requests", "most_tokens")}
    ratios = [r["rise_ratio"] for r in rows if "rise_ratio" in r]
    close = sum(0.5 <= x <= 2.0 for x in ratios)
    conditions = {"right": bool(scored) and right["f3"] >= MIN_RIGHT * len(scored),
                  "beats_counting": right["f3"] > max(right["most_requests"], right["most_tokens"]),
                  "size": bool(ratios) and close >= 0.9 * len(ratios)}
    verdict = "INCONCLUSIVE" if len(scored) < MIN_CASES else "PASS" if all(conditions.values()) else "FAIL"
    return {"verdict": verdict, "scored": len(scored), "right": right, "conditions": conditions,
            "rises_within_factor_2": [close, len(ratios)], "cases": rows}


async def trial(case, subset, log, upstream, model, pid):
    import aiohttp
    from gateway.app import create_app, load_config
    from scripts.fairness import backend_for
    from stress.mock_vllm import serve

    async with backend_for(upstream) as backend:
        config = replace(load_config(ROOT / "configs/gateway.yaml"), upstream_url=backend, log_path=log, group_limits={})
        async with serve(create_app(config)) as gateway, aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(limit=0)) as client:
            start = perf_counter()

            async def send(tenant, at):
                load = case.loads[tenant]
                await asyncio.sleep(max(0, start + at - perf_counter()))
                sent, first, finished = perf_counter(), None, False
                body = {"prompt": f"request {uuid4().hex} " + " ".join(["fixture"] * load.words), "stream": True,
                        "max_tokens": load.output, **({"ignore_eos": True, "model": model} if model else {})}
                async with client.post(gateway + "/v1/completions", headers={"X-Group": tenant}, json=body) as response:
                    async for line in response.content:
                        if first is None and line.startswith(b"data:") and b"[DONE]" not in line:
                            first = perf_counter() - sent
                        finished = finished or line.strip() == b"data: [DONE]"  # missing when the server died mid-answer
                    return {"tenant": tenant, "arrival": at, "prompt": load.words + PREFIX_TOKENS, "output": load.output,
                            "ttft": first if finished else None}

            async def pause():
                await asyncio.sleep(PAUSE_AT_S)
                try:
                    os.kill(pid, signal.SIGSTOP)
                    await asyncio.sleep(PAUSE_S)
                finally:
                    os.kill(pid, signal.SIGCONT)

            jobs = [send(t, at) for t, at in arrivals(case, subset)]
            if case.pause and pid:
                jobs.append(pause())
            done = await asyncio.gather(*jobs)
    return [r for r in done if r]


async def run(out, upstream, model, pid, repeats):
    out.mkdir(parents=True, exist_ok=False)
    plan = [(case, subset, repeat) for case in cases() for subset in subsets(case) for repeat in range(repeats)]
    Random(61).shuffle(plan)  # a slow drift of the server must not line up with one case
    with (out / "f3_cases.jsonl").open("w", encoding="utf-8") as file:
        for case, subset, repeat in plan:
            rows = await trial(case, subset, out / "gateway.jsonl", upstream, model, pid)
            file.write(json.dumps({"case": case.name, "subset": subset, "repeat": repeat, "rows": rows}) + "\n")
            file.flush()
            if failed := sum(r["ttft"] is None for r in rows):
                raise SystemExit(f"INVALID run, stopped: {failed} of {len(rows)} requests failed in {case.name} {subset}")
            print(case.name, "+".join(subset), repeat, flush=True)


def load(path, repeats=REPEATS):
    runs = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        if any(x["ttft"] is None for x in r["rows"]):
            raise ValueError(f"INVALID run: a request failed in {r['case']} {r['subset']}")
        runs.setdefault(r["case"], {}).setdefault(frozenset(r["subset"]), {})[r["repeat"]] = [Logged(**x) for x in r["rows"]]
    out = {}
    for case in cases():
        got = runs.get(case.name, {})
        if any(set(got.get(frozenset(s), {})) != set(range(repeats)) for s in subsets(case)):
            raise ValueError(f"INVALID run: {case.name} is incomplete")
        out[case.name] = {"p95": {s: median(quantile([r.ttft for r in rows if r.tenant == VICTIM], 0.95)
                                            for rows in reps.values()) for s, reps in got.items()},
                          "log": got[frozenset(case.loads)][0]}
    return out


def simulated(seed, spread):
    """Measurements from a server whose five step constants each differ from F3's by up to `spread`."""
    random = Random(seed)
    engine = replace(SERVER, **{n: getattr(SERVER, n) * random.uniform(1 - spread, 1 + spread) for n in CONSTANTS})
    out = {}
    for case in cases():
        p95, log = {}, None
        for subset in subsets(case):
            values = []
            for _ in range(REPEATS):
                requests = [Request(at + random.uniform(0, 0.004), case.loads[t].words + PREFIX_TOKENS - random.randint(0, 6),
                                    case.loads[t].output, t) for t, at in arrivals(case, subset)]
                rows = [Logged(r.request.tenant, r.request.arrival, r.request.prompt, r.request.output,
                               r.ttft + (max(0.0, PAUSE_S + PAUSE_AT_S - r.request.arrival)
                                         if case.pause and r.first_token > PAUSE_AT_S else 0.0))
                        for r in simulate(requests, engine)]
                values.append(quantile([r.ttft for r in rows if r.tenant == VICTIM], 0.95))
                log = rows if len(subset) == len(case.loads) else log
            p95[frozenset(subset)] = median(values)
        out[case.name] = {"p95": p95, "log": log}
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    measure = commands.add_parser("run")
    measure.add_argument("--out", type=Path, required=True)
    measure.add_argument("--upstream", help="real vLLM base URL; default is the CPU mock")
    measure.add_argument("--model")
    measure.add_argument("--pid", type=int, help="our own vLLM server, paused for the pause cases")
    measure.add_argument("--repeats", type=int, default=REPEATS)
    score = commands.add_parser("score")
    score.add_argument("data", type=Path)
    score.add_argument("--json-out", type=Path)
    rehearse = commands.add_parser("rehearse")
    rehearse.add_argument("--servers", type=int, default=20)
    rehearse.add_argument("--spread", type=float, default=0.15)
    args = parser.parse_args(argv)
    if args.command == "run":
        if args.upstream and not (args.model and args.pid):
            parser.error("--upstream needs --model and --pid")
        asyncio.run(run(args.out, args.upstream, args.model, args.pid, args.repeats))
        return 0
    if args.command == "rehearse":
        results = [judge(simulated(seed, args.spread)) for seed in range(args.servers)]
        total = sum(r["scored"] for r in results)
        print(json.dumps({"status": "MODELED", "servers": args.servers, "spread": args.spread, "scored": total,
                          "right": {k: sum(r["right"][k] for r in results) / total for k in results[0]["right"]},
                          "passes": sum(r["verdict"] == "PASS" for r in results),
                          "wrong": sorted(f"{c['case']}: {c['truth']} -> {c['f3']}" for r in results for c in r["cases"]
                                          if c["truth"] not in ("UNSURE", "INVALID", c["f3"])),
                          "unsure_truth": sorted(c["case"] for r in results for c in r["cases"] if c["truth"] == "UNSURE")},
                         indent=2))
        return 0
    manifest = json.loads((args.data.parents[1] / "manifest.json").read_text(encoding="utf-8"))
    if manifest["status"] != "completed":
        raise SystemExit("INVALID run: its manifest is not completed, nothing is scored")
    result = judge(load(args.data))
    text = json.dumps(result, indent=2, allow_nan=False) + "\n"
    if args.json_out:
        args.json_out.write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0 if result["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
