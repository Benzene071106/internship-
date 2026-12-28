"""The second F3 test: new cases for the frozen F3 v4, and enough cases with several guilty teams to judge shared blame.

Plan and pass marks: docs/evidence/f3_second_prereg.md. It goes through the Gateway, and F3 reads the Gateway's own log.

    python scripts/f3_second.py --plan               # the cases and what is expected
    python scripts/f3_second.py --rehearse           # the scoring on 20 simulated servers. MODELED, never a DGX result
    python scripts/f3_second.py --base URL --model NAME --pid PID --vllm-log FILE --out DIR    # measure; --resume to continue
    python scripts/f3_second.py --score DIR          # once
"""
import argparse
import asyncio
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, replace
import json
import os
from pathlib import Path
from random import Random
import signal
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from b200.loadtest import parse_kv_cache_tokens  # noqa: E402
from enginesim import Request, quantile, simulate  # noqa: E402
from scripts.f3_cases import PAUSE_AT_S, PAUSE_S, PREFIX_TOKENS, REPEATS, SERVER, TARGET_S, VICTIM, Case, Load, rival, subsets, truth  # noqa: E402
from scripts.f3_shared_cases import measured_parts, right  # noqa: E402
from scripts.gpu_alone import GROWTH_MIB, LIMIT_MIB  # noqa: E402
from stress.mock_vllm import loopback  # noqa: E402
from twinloop import f3_loop  # noqa: E402
from twinloop.f3_incident import CONSTANTS, Logged, explain  # noqa: E402
from twinloop.f3_shared import named, shares  # noqa: E402

MIN_CLEAR, MIN_RIGHT = 20, 0.95        # F3 v4, as in J6
MIN_SHARED, MIN_SHARED_RIGHT = 10, 0.90  # shared blame, as in its first plan
SMALL_SHARE = 0.10                     # a team with less than this of the delay is innocent
# The first four seeds of each hundred (all, if fewer) on which v4 says UNSURE on at least 4 of 5 simulated servers.
SHARED_SEEDS = {"victim+CSE": (9016, 9048, 9058, 9073), "victim+OPS": (9125, 9132, 9174),
                "CSE+OPS": (9203, 9206, 9211, 9212), "all": (9301, 9302, 9306, 9308)}
RANDOM_SEEDS = range(9400, 9412)       # not chosen at all


@dataclass(frozen=True)
class Burst(Load):
    span: float = 2.0  # seconds


def small(r):
    return Burst(r.randint(5, 14), r.randint(100, 350), r.choice((32, 64, 128)))


def tiny(r):
    return Burst(r.randint(80, 140), 16, 8)  # the most requests, almost no work


def busy(r):
    rate, words = r.randint(30, 160), r.choice((64, 256, 256, 700, 1500))
    return Burst(max(5, min(rate, 90_000 // (2 * (words + PREFIX_TOKENS)))), words, r.choice((32, 128, 300)))


def late(r):
    return Burst(r.randint(40, 70), r.randint(2000, 3000), 16, 2.1)  # the most tokens, after the victim's last request


def shared_case(kind, seed):
    r = Random(seed)
    bystander = late if kind.startswith("victim") and seed % 2 == 0 else small  # half of these: counting tokens misleads
    guilty = {"victim+CSE": (VICTIM, "CSE"), "victim+OPS": (VICTIM, "OPS"), "CSE+OPS": ("CSE", "OPS"), "all": (VICTIM, "CSE", "OPS")}[kind]
    return Case(f"shared {kind} {seed}", {t: busy(r) if t in guilty else bystander(r) for t in (VICTIM, "CSE", "OPS")})


def random_case(seed):
    r = Random(seed)
    return Case(f"random {seed}", {t: busy(r) if r.random() < 0.6 else small(r) for t in (VICTIM, "CSE", "OPS")})


def clear_cases():
    """One clear cause each. The numbers are the first draw of this seed; nothing was drawn again."""
    r, out = Random(1228), []
    for i in range(3):
        a, b = ("CSE", "OPS") if i % 2 else ("OPS", "CSE")
        victim = lambda: Burst(r.randint(10, 25), r.randint(100, 400), r.choice((64, 128, 200)))
        after = late(r)
        out += [
            Case(f"flood {i}", {VICTIM: victim(), a: Burst(r.randint(200, 450), r.randint(200, 400), r.choice((64, 128, 200))), b: small(r)}),
            Case(f"long prompts {i}", {VICTIM: victim(), a: Burst(r.randint(20, 45), r.randint(2200, 3500), r.choice((16, 32, 64))), b: tiny(r)}),
            Case(f"slots {i}", {VICTIM: victim(), a: Burst(r.randint(320, 450), 16, r.randint(350, 600)), b: after}),
            Case(f"self {i}", {VICTIM: Burst(r.randint(200, 350), r.randint(200, 350), 128) if i else Burst(r.randint(35, 60), r.randint(2000, 3000), 64),
                               a: tiny(r), b: small(r)}),
            Case(f"long burst {i}", {VICTIM: replace(victim(), span=6.0), a: Burst(r.randint(120, 200), r.randint(250, 400), 128, 0.0, 6.0), b: replace(small(r), span=6.0)}),
            Case(f"four teams {i}", {VICTIM: victim(), a: Burst(r.randint(200, 400), r.randint(200, 400), 128), b: tiny(r), "MECH": small(r)}),
            Case(f"calm {i}", {VICTIM: small(r), a: small(r), b: small(r)}),
            Case(f"pause {i}", {VICTIM: small(r), a: small(r), b: small(r)}, True)]
    return out


def open_cases():
    """Any cause, often several."""
    return [shared_case(kind, seed) for kind, seeds in SHARED_SEEDS.items() for seed in seeds] + [random_case(seed) for seed in RANDOM_SEEDS]


def trials():
    """Every measurement, shuffled, so that a slow drift of the server does not line up with one case."""
    plan = [(case, subset, repeat) for case in clear_cases() + open_cases() for subset in subsets(case) for repeat in range(REPEATS)]
    Random(1229).shuffle(plan)
    return plan


def arrivals(case, subset):
    return sorted(((t, load.start + i / load.rate) for t in subset for load in [case.loads[t]] for i in range(int(load.span * load.rate))),
                  key=lambda a: (a[1], a[0]))


def key(case, subset, repeat):
    return f"{case.name}|{'+'.join(subset)}|{repeat}"


async def measure(case, subset, base, model, pid):
    """One trial through a fresh Gateway. Returns the victim's TTFTs as its clients saw them (None: failed) and the Gateway's log."""
    import aiohttp
    from gateway.app import create_app, load_config
    from stress.mock_vllm import serve

    with TemporaryDirectory() as folder:
        log = Path(folder) / "gateway.jsonl"
        config = replace(load_config(ROOT / "configs/gateway.yaml"), upstream_url=base, log_path=log, group_limits={})
        async with serve(create_app(config)) as gateway, aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=0)) as http:
            start = perf_counter() + 0.1

            async def send(tenant, at):
                load, first, finished = case.loads[tenant], None, False
                body = {"model": model, "prompt": f"request {uuid4().hex} " + " ".join(["fixture"] * load.words), "stream": True,
                        "max_tokens": load.output, "ignore_eos": True}
                await asyncio.sleep(max(0, start + at - perf_counter()))
                sent = perf_counter()
                try:
                    async with http.post(gateway + "/v1/completions", headers={"X-Group": tenant}, json=body) as response:
                        async for line in response.content:
                            if first is None and line.startswith(b"data:") and b"[DONE]" not in line:
                                first = perf_counter() - sent
                            finished = finished or line.strip() == b"data: [DONE]"
                except aiohttp.ClientError:
                    pass
                return tenant, first if finished else None

            async def pause():
                await asyncio.sleep(0.1 + PAUSE_AT_S)
                try:
                    os.kill(pid, signal.SIGSTOP)
                    await asyncio.sleep(PAUSE_S)
                finally:
                    os.kill(pid, signal.SIGCONT)

            stopped = asyncio.create_task(pause()) if case.pause and pid else None
            done = await asyncio.gather(*(send(*a) for a in arrivals(case, subset)))
            if stopped:
                await stopped
        rows = f3_loop.read_log(log)
    failed = sum(ttft is None for _, ttft in done) + abs(len(rows) - len(done))
    return {"failed": failed, "ttft": [ttft for tenant, ttft in done if tenant == VICTIM], "log": [asdict(r) for r in rows]}


async def gpu():
    """(memory in MiB, utilization in %) of GPU 0, everybody's together."""
    process = await asyncio.create_subprocess_exec("nvidia-smi", "-i", "0", "--query-gpu=memory.used,utilization.gpu",
                                                   "--format=csv,noheader,nounits", stdout=asyncio.subprocess.PIPE)
    text, _ = await process.communicate()
    memory, used = text.decode().split(",")
    return int(memory), int(used)


class Level:
    """The memory in use must stand still, but our own vLLM may step up once, at its first load (scripts/gpu_alone.py)."""
    def __init__(self, memory):
        self.memory, self.grown = memory, False

    def moved(self, memory):
        if not self.grown and LIMIT_MIB < memory - self.memory <= GROWTH_MIB:
            self.memory, self.grown = memory, True
        return abs(memory - self.memory) > LIMIT_MIB


async def alone(level):
    """Between two trials our server does nothing, so any use of the GPU is somebody else's."""
    for _ in range(3):
        await asyncio.sleep(1.5)
        memory, used = await gpu()
        if level.moved(memory):
            return False
        if used < 5:
            return True
    return False


def saved(path):
    """The trials that are done. A last line that was cut off by a kill is removed."""
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8")
    if text and not text.endswith("\n"):
        path.write_text(text := text[:text.rfind("\n") + 1], encoding="utf-8", newline="\n")
    return {row["key"]: row for row in map(json.loads, text.splitlines())}


async def collect(path, base, model, pid, kv_tokens, watch=True, plan=None):
    """Measure what is missing. Raises SystemExit when a visitor comes or a request fails."""
    done, plan = saved(path), plan or trials()
    level = Level((await gpu())[0]) if watch else None
    if watch and not await alone(level):
        raise SystemExit("PAUSED: someone else is using the GPU. Nothing is lost; start again later.")
    with path.open("a", encoding="utf-8", newline="\n") as file:
        for number, (case, subset, repeat) in enumerate(plan, 1):
            name = key(case, subset, repeat)
            if name in done:
                continue
            moved = False

            async def look():
                nonlocal moved
                while True:
                    moved = level.moved((await gpu())[0]) or moved
                    await asyncio.sleep(2)
            looking = asyncio.create_task(look()) if watch else None
            try:
                row = await measure(case, subset, base, model, pid)
            finally:
                if looking:
                    looking.cancel()
                    await asyncio.gather(looking, return_exceptions=True)
            if watch and (moved or not await alone(level)):  # Decided before anything about the result is looked at.
                raise SystemExit(f"PAUSED before trial {number} of {len(plan)}: someone else is using the GPU. "
                                 "That trial is dropped, the others are kept; start again later.")
            file.write(json.dumps({"key": name, "pid": pid, "kv_tokens": kv_tokens, **row}) + "\n")
            file.flush()
            if row["failed"]:
                raise SystemExit(f"INVALID: {row['failed']} requests failed in {name} although nobody else was there")
            print(f"trial {number} of {len(plan)}: {name}", flush=True)


def ask(case, log, engine=SERVER):
    return explain(log, dict.fromkeys(case.loads, TARGET_S), engine)["victims"][VICTIM]


def most(log, count, weight):
    """A simple rule to beat: name the `count` teams that sent the most."""
    totals = Counter()
    for r in log:
        totals[r.tenant] += weight(r)
    return tuple("SELF" if t == VICTIM else t for t, _ in totals.most_common(count))


def judge(measured):
    """`measured`: {case name: ({frozenset: victim's TTFT p95}, log of the first run with everybody, engine)}."""
    clear, several, blamed = [], [], []
    for case in clear_cases() + open_cases():
        p95, log, engine = measured[case.name]
        found, everyone = ask(case, log, engine), p95[frozenset(case.loads)]
        expected, _ = truth(case, p95)
        parts = None if case.pause else measured_parts(case, p95)
        real = shares(parts) if parts else {}
        if found["answer"] in case.loads and (everyone <= TARGET_S or real.get(found["answer"], 0.0) < SMALL_SHARE):
            blamed.append(case.name)
        row = {"case": case.name, "truth": expected, "f3": found["answer"], "measured_shares": {t: round(s, 2) for t, s in real.items()},
               "f3_v5": f3_loop.explain([f3_loop.Timed(**vars(r)) for r in log], dict.fromkeys(case.loads, TARGET_S), engine)["victims"][VICTIM]["answer"]}
        if not case.name.startswith(("shared", "random")):
            row |= {"most_requests": rival(log, lambda r: 1), "most_tokens": rival(log, lambda r: r.prompt + r.output)}
            if parts and expected in case.loads:
                row["rise_ratio"] = found["rise_s"][expected] / parts[expected]
            clear.append(row)
        else:
            names = named(VICTIM, found)
            row |= {"names": names, "right": right(names, everyone, parts)}
            row["fixed"] = {"+".join(pair): right(pair, everyone, parts) for pair in (("SELF", "CSE"), ("SELF", "OPS"), ("CSE", "OPS"))}
            row["two_most_tokens"] = right(most(log, 2, lambda r: r.prompt + r.output), everyone, parts)
            several.append(row)
    scored = [r for r in clear if r["truth"] not in ("UNSURE", "INVALID")]
    hits = {who: sum(r[who] == r["truth"] for r in scored) for who in ("f3", "most_requests", "most_tokens")}
    ratios = [r["rise_ratio"] for r in clear if "rise_ratio" in r]
    close = sum(0.5 <= x <= 2.0 for x in ratios)
    good = (hits["f3"] >= MIN_RIGHT * len(scored) and hits["f3"] > max(hits["most_requests"], hits["most_tokens"])
            and bool(ratios) and close >= 0.9 * len(ratios))
    unsure = [r for r in several if r["f3"] == "UNSURE"]
    correct = sum(r["right"] for r in unsure)
    simple = {**{pair: sum(r["fixed"][pair] for r in unsure) for pair in ("SELF+CSE", "SELF+OPS", "CSE+OPS")},
              "two_most_tokens": sum(r["two_most_tokens"] for r in unsure)}
    drawn = [r for r in several if r["case"].startswith("random") and r["truth"] != "UNSURE"]
    return {"f3_v4": {"verdict": "INCONCLUSIVE" if len(scored) < MIN_CLEAR else "PASS" if good else "FAIL", "scored": len(scored),
                      "right": hits, "rises_within_factor_2": [close, len(ratios)]},
            "shared_blame": {"verdict": "INCONCLUSIVE" if len(unsure) < MIN_SHARED else
                             "PASS" if correct >= MIN_SHARED_RIGHT * len(unsure) and correct > max(simple.values()) else "FAIL",
                             "v4_unsure": len(unsure), "right": correct, "simple_rules_right": simple},
            "random_cases": {"clear_truth": len(drawn), "v4_right": sum(r["f3"] == r["truth"] for r in drawn),
                             "v4_unsure": sum(r["f3"] == "UNSURE" for r in drawn)},
            "v5_differs_from_v4": [r["case"] for r in clear + several if r["f3_v5"] != r["f3"]],
            "innocent_team_blamed_by_v4": blamed, "cases": clear + several}


def load(path):
    done = saved(path)
    if bad := [name for name, row in done.items() if row["failed"]]:
        raise SystemExit(f"INVALID: requests failed in {bad}; nothing is scored")
    if missing := [key(*t) for t in trials() if key(*t) not in done]:
        raise SystemExit(f"{len(missing)} trials are missing; nothing is scored")
    out = {}
    for case in clear_cases() + open_cases():
        p95 = {frozenset(s): median(quantile(done[key(case, s, i)]["ttft"], 0.95) for i in range(REPEATS)) for s in subsets(case)}
        row = done[key(case, tuple(case.loads), 0)]
        out[case.name] = p95, [f3_loop.Timed(**r) for r in row["log"]], replace(SERVER, kv_tokens=row["kv_tokens"])
    return out


def simulated(seed, spread):
    """The same measurements on a server whose speed differs from F3's in every constant by up to `spread`."""
    r = Random(seed)
    engine = replace(SERVER, **{n: getattr(SERVER, n) * r.uniform(1 - spread, 1 + spread) for n in CONSTANTS})
    out = {}
    for case in clear_cases() + open_cases():
        p95, first = {}, None
        for subset in subsets(case):
            values = []
            for repeat in range(REPEATS):
                rows = [Logged(x.request.tenant, x.request.arrival, x.request.prompt, x.request.output,
                               x.ttft + (max(0.0, PAUSE_S + PAUSE_AT_S - x.request.arrival) if case.pause and x.first_token > PAUSE_AT_S else 0.0))
                        for x in simulate([Request(at + r.uniform(0, 0.004), case.loads[t].words + PREFIX_TOKENS - r.randint(0, 6),
                                                   case.loads[t].output, t) for t, at in arrivals(case, subset)], engine)]
                values.append(quantile([x.ttft for x in rows if x.tenant == VICTIM], 0.95))
                if len(subset) == len(case.loads) and repeat == 0:
                    first = rows
            p95[frozenset(subset)] = median(values)
        out[case.name] = p95, first, SERVER
    return out


def rehearsal(arguments):
    return judge(simulated(*arguments))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--plan", action="store_true")
    action.add_argument("--rehearse", action="store_true")
    action.add_argument("--base", type=loopback)
    action.add_argument("--score", type=Path, metavar="DIR")
    parser.add_argument("--spread", type=float, default=0.15)
    parser.add_argument("--model")
    parser.add_argument("--vllm-log", type=Path, help="gives the size of the KV cache")
    parser.add_argument("--out", type=Path, help="folder of the run")
    parser.add_argument("--resume", action="store_true", help="go on with the trials that a stopped start left in --out")
    parser.add_argument("--pid", type=int, help="our own vLLM server, paused for the pause cases")
    args = parser.parse_args(argv)
    if args.plan:
        print("| Case | " + " | ".join((VICTIM, "CSE", "OPS", "MECH")) + " | v4 | Shared blame |\n|---|---|---|---|---|---|---|")
        for name, (_, log, engine) in simulated(0, 0.0).items():
            case = next(c for c in clear_cases() + open_cases() if c.name == name)
            found = ask(case, log, engine)
            cells = [f"{b.rate}/s × {b.words} → {b.output}" if (b := case.loads.get(t)) else "" for t in (VICTIM, "CSE", "OPS", "MECH")]
            print("| " + " | ".join((name, *cells, found["answer"], ", ".join(named(VICTIM, found)))) + " |")
        return 0
    if args.rehearse:
        with ProcessPoolExecutor() as pool:
            results = list(pool.map(rehearsal, [(seed, args.spread) for seed in range(20)]))
        total = lambda part, name: sum(r[part][name] for r in results)
        print(json.dumps({"status": "MODELED", "spread": args.spread, "servers": len(results),
                          "f3_v4": Counter(r["f3_v4"]["verdict"] for r in results), "scored": total("f3_v4", "scored"),
                          "right": {who: sum(r["f3_v4"]["right"][who] for r in results) for who in ("f3", "most_requests", "most_tokens")},
                          "misses": Counter(f"{c['case']}: {c['truth']} -> {c['f3']}" for r in results for c in r["cases"]
                                            if not c["case"].startswith(("shared", "random")) and c["truth"] not in ("UNSURE", "INVALID", c["f3"])),
                          "shared_blame": Counter(r["shared_blame"]["verdict"] for r in results), "v4_unsure": total("shared_blame", "v4_unsure"),
                          "shared_right": total("shared_blame", "right"),
                          "simple_rules_right": dict(sum((Counter(r["shared_blame"]["simple_rules_right"]) for r in results), Counter())),
                          "innocent_team_blamed": sum(len(r["innocent_team_blamed_by_v4"]) for r in results)}, indent=2))
        return 0
    folder = args.score or args.out
    path = folder and folder / "trials.jsonl"
    if args.score:
        result = judge(load(path))
        with (folder / "verdict.json").open("x", encoding="utf-8", newline="\n") as file:
            file.write(json.dumps(result, indent=2, allow_nan=False) + "\n")
        print(json.dumps({name: value for name, value in result.items() if name != "cases"}, indent=2))
        return 0
    if not (args.model and args.pid and args.vllm_log and folder and (kv_tokens := parse_kv_cache_tokens(args.vllm_log))):
        parser.error("--base needs --model, --pid, --out and a --vllm-log that states the KV cache size")
    if path.exists() and not args.resume:
        parser.error(f"{path} is left from a stopped start; use --resume")
    asyncio.run(collect(path, args.base, args.model, args.pid, kv_tokens))
    load(path)  # complete, or it stops here
    (folder / "result.json").write_text(json.dumps({"status": "COMPLETE", "trials": len(trials())}) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
