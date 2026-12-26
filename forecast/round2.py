"""F4, second round on real vLLM: 39 new episodes for the repaired rule, v6. Marks and predictions: docs/evidence/f4_round2_prereg.md.

  python -m forecast.round2 --choose                     # CPU: writes the episodes (already done, in docs/)
  python -m forecast.round2 --plan                       # the predictions, SIMULATED
  python -m forecast.round2 --rehearse --out DIR         # laptop, one minute and a half, scores nothing
  python -m forecast.round2 --base URL --model NAME --pid PID --vllm-log FILE --out DIR    # DGX, about 210 minutes
  python -m forecast.round2 --score DIR                  # once

A stopped measurement goes on with the missing episodes if --resume is added. The measuring code is that of forecast.trouble.
"""
from __future__ import annotations

from argparse import ArgumentParser
import asyncio
import gzip
import json
import math
from pathlib import Path
import random
from urllib.parse import urlsplit

import numpy as np

from forecast import core, evaluate, j3, simulated, trouble, v5
from forecast.trouble import SECONDS, TARGET_S, USEFUL_S, Case

FILE = evaluate.ROOT / "docs/f4_round2_episodes.json.gz"
WANTED = {"rise": 14, "rise that ends": 4, "stall": 8, "calm": 2, "public breach": 8, "public near miss": 3}
SEED, SPEED = 2026, 6.0   # J3 replayed the same public days at speed 4
WARNED, RIGHT = 0.75, 0.65
RISING = ("rise", "public breach")


def synthetic(kind: str, rng: random.Random) -> Case:
    """Five minutes of chats and one more kind of request, both random. Not a shape of the first round."""
    prompt, output = (int(math.exp(rng.uniform(math.log(low), math.log(high)))) for low, high in ((150, 2400), (300, 1500)))
    filling = 0.5 * evaluate.engine(1, 1).kv_tokens / ((prompt + output / 2) * output * 0.045)
    stop, stall = SECONDS, None
    if kind.startswith("rise"):
        rate = filling * rng.uniform(1.2, 2.6)
        stop = SECONDS if kind == "rise" else rng.uniform(150, 210)
    elif kind == "stall":
        rate, stall = filling * rng.uniform(0.1, 0.6), (rng.uniform(90, 150), rng.uniform(20, 90))
    else:
        rate = filling * rng.uniform(0.2, 0.4)

    def poisson(rate):
        at = 0.0
        while (at := at + rng.expovariate(rate)) < SECONDS:
            yield at
    rows = [(at, 300, 128) for at in poisson(rng.uniform(1, 4))]
    rows += [(at, prompt, output) for at in poisson(min(rate, 40)) if at < stop and (not kind.startswith("rise") or rng.random() < at / SECONDS)]
    return Case(kind, sorted((round(at, 3), one, two) for at, one, two in rows), stall)


def fits(case: Case) -> bool:
    """Does the simulated server do what the kind says? No warning is looked at."""
    world = trouble.with_stall(case.rows, case.stall, SECONDS)
    slow, peak = world.breach(TARGET_S), world.series.kv.max()
    onsets = world.series.t[core.onsets(slow)]
    if case.kind in RISING:
        return len(onsets) > 0 and 100 <= onsets[0] <= 285 and bool(evaluate.cache_full(world.series, slow)[0])
    if case.kind in ("rise that ends", "public near miss"):
        return not len(onsets) and 0.5 <= peak < 0.9
    return case.kind == "stall" or not len(onsets) and peak < 0.5


def public(rng: random.Random) -> list[Case]:
    """BurstGPT moments at another speed that share no minute with an episode of J3."""
    from twinpipe.burstgpt import load
    rows = load(evaluate.ROOT / "data/BurstGPT_1.csv", evaluate.ROOT / "configs/burstgpt_split.yaml").rows
    old = simulated.traffic(rows, (0, 47), evaluate.SPEED, j3.SEED)
    at_old, shapes = np.array([one[0] for one in old]), {}
    for index, one in enumerate(old):
        shapes.setdefault(one[1:3], []).append(index)
    used = []  # J3's file has no start times: find them by its first requests
    for episode in j3.read_plan():
        begin = [tuple(row[1:]) for row in episode["requests"][:20]]
        (start,) = [i for i in shapes[begin[0]] if [one[1:3] for one in old[i:i + 20]] == begin]
        used.append(at_old[start] * evaluate.SPEED)
    new = simulated.traffic(rows, (0, 47), SPEED, SEED)
    arrival, cases = np.array([one[0] for one in new]), []
    for kind, begin in j3.find_episodes(new):
        begin += j3.BEFORE_S - 220  # five minutes: 220 s before the moment
        if all(begin * SPEED > one + 400 * evaluate.SPEED or (begin + SECONDS) * SPEED < one - 60 * evaluate.SPEED for one in used):
            low, high = np.searchsorted(arrival, [begin, begin + SECONDS])
            cases.append(Case(f"public {kind}", [(round(at - begin, 3), prompt, output) for at, prompt, output, _ in new[low:high]], None))
    rng.shuffle(cases)
    return cases


def choose() -> list[Case]:
    rng, chosen = random.Random(SEED), []
    found = public(rng)
    for kind, wanted in WANTED.items():
        pool = iter(case for case in found if case.kind == kind) if kind.startswith("public") else iter(lambda: synthetic(kind, rng), None)
        good = (case for case in pool if fits(case))
        chosen += [case for _, case in zip(range(wanted), good)]
    rng.shuffle(chosen)
    return chosen


def read() -> list[Case]:
    with gzip.open(FILE, "rt", encoding="utf-8") as file:
        return [Case(one["kind"], [tuple(row) for row in one["requests"]], one["stall"] and tuple(one["stall"])) for one in json.load(file)]


def judge(cases: list[Case], worlds: dict[int, simulated.World]) -> dict:
    """Every rule on the same readings. A rise or a public breach counts if the target was broken with a full cache."""
    result = {}
    for name, rule in v5.RULES.items():
        rows = [trouble.judge(case.kind, worlds[number], rule) for number, case in enumerate(cases)]
        leads = []
        for number, row in enumerate(rows):
            full = evaluate.cache_full(worlds[number].series, worlds[number].breach(TARGET_S))
            if row["kind"] in RISING and len(full) and full[0]:
                leads.append(row["lead_s"] or 0)
        false = {kind: sum(row["false"] for row in rows if row["kind"] == kind) for kind in WANTED}
        warnings = sum(len(row["warnings_s"]) for row in rows)
        result[name] = {"breaches": len(leads), "in_time": sum(lead >= USEFUL_S for lead in leads),
                        "mean_lead_s": float(np.mean(leads)) if leads else 0.0, "median_lead_s": float(np.median(leads)) if leads else 0.0,
                        "false": sum(false.values()), "false_by_kind": false, "warnings": warnings,
                        "right": 1 - sum(false.values()) / warnings if warnings else None}
    old, new = result["v3"], result["v6"]
    enough = new["breaches"] >= 12

    def verdict(passed):
        return "NO VERDICT" if not enough else "PASS" if passed else "FAIL"
    return {"v6 is better than the live rule": verdict(new["in_time"] >= old["in_time"] and new["mean_lead_s"] > old["mean_lead_s"] + 1
                                                       and new["false"] <= old["false"]),
            "v6 is good enough": verdict(new["in_time"] >= WARNED * new["breaches"] and (new["right"] or 0) >= RIGHT
                                         and not new["false_by_kind"]["calm"]),
            "rules": result}


def plan() -> str:
    lines = ["| Server | Rule | Warned in time | Mean / median warning | False warnings | Of those after a stall | Warnings right | "
             "v6 better | v6 good enough |", "|---|---|---:|---:|---:|---:|---:|---|---|"]
    cases = read()
    for server, speed in v5.SERVERS.items():
        engine = evaluate.engine(*speed)
        found = judge(cases, {number: v5.come_late(trouble.with_stall(case.rows, case.stall, SECONDS, engine), number)
                              for number, case in enumerate(cases)})
        for name, row in found["rules"].items():
            verdicts = [found["v6 is better than the live rule"], found["v6 is good enough"]] if name == "v6" else ["", ""]
            lines.append(f"| {server} | {name} | {row['in_time']} of {row['breaches']} | {row['mean_lead_s']:.0f} / {row['median_lead_s']:.0f} s | "
                         f"{row['false']} | {row['false_by_kind']['stall']} | {row['right']:.0%} | {verdicts[0]} | {verdicts[1]} |")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = ArgumentParser(description=__doc__.splitlines()[0])
    action = parser.add_mutually_exclusive_group(required=True)
    for name in ("--choose", "--plan", "--rehearse"):
        action.add_argument(name, action="store_true")
    action.add_argument("--base")
    action.add_argument("--score", type=Path)
    parser.add_argument("--model", default="Qwen/Qwen3-32B-FP8")
    parser.add_argument("--pid", type=int)
    parser.add_argument("--vllm-log", type=Path, help="not used here; the runner starts every test in the same way")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--resume", action="store_true", help="go on with the episodes that a stopped start did not finish")
    args = parser.parse_args(argv)
    if args.choose:
        text = json.dumps([{"kind": case.kind, "stall": case.stall, "requests": case.rows} for case in choose()], separators=(",", ":"))
        FILE.write_bytes(gzip.compress(text.encode(), mtime=0))
        return 0
    if args.plan:
        print(plan())
        return 0
    cases = read()
    if args.score:
        print(json.dumps(judge(cases, trouble.measured(args.score, cases)), indent=1))
        return 0
    if args.out is None or args.base and (args.pid is None or urlsplit(args.base).hostname not in ("127.0.0.1", "localhost")):
        parser.error("--out is needed, and with --base also --pid and an address on this machine")
    if not args.resume and any(args.out.glob("*/times.json")):
        parser.error(f"{args.out} holds episodes of an earlier start: use --resume, or a new folder")
    args.out.mkdir(parents=True, exist_ok=True)
    if args.rehearse:
        kinds = [case.kind for case in cases]
        work = trouble.rehearse(args.out, numbers=[kinds.index("calm"), kinds.index("stall")], cases=cases)
    else:
        work = trouble.measure(args.base.rstrip("/"), args.model, args.pid, args.out, list(range(len(cases))), cases=cases)
    asyncio.run(trouble.interruptible(work))
    (args.out / "result.json").write_text(json.dumps({"source": "REHEARSAL, not a GPU" if args.rehearse else "vLLM", "complete": True}) + "\n",
                                          encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
