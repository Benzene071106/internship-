"""F4 v5: v3 without the trend across a stall. F4 v6: v5 that looks back the full 30 s. Page and pass marks: docs/f4_v5.md.

v3 stays as it is. All are judged on the same DGX runs:

  python -m forecast.v5 --plan                  # the predictions, SIMULATED
  python -m forecast.v5 --episodes 11000 600    # the rules on random simulated episodes, from this seed on
  python -m forecast.v5 --j3 DIR                # the folder of forecast.j3
  python -m forecast.v5 --trouble DIR           # the folder of forecast.trouble
  python -m forecast.v5 --worst-case DIR        # the folder of forecast.worst_case
"""
from __future__ import annotations

from argparse import ArgumentParser
import copy
from dataclasses import replace
import json
import math
from multiprocessing import Pool
from pathlib import Path
import random

import numpy as np

from forecast import core, evaluate, j3, simulated, trouble, worst_case
from forecast.trouble import SOON_S, TARGET_S, USEFUL_S

QUIET_S = 30.0  # as long as v3 looks back
RULES = {"v3": core.Watcher}  # and v5 and v6, below
SERVERS = {"as fitted": (1, 1), "20% slower": (1.2, 1), "15% faster": (.85, 1), "10% less cache": (1, .9)}  # step time, cache


class Watcher(core.Watcher):
    """v3, but only the level counts for 30 s after a stall, a failed reading or a gap.

    While a server works, its cache use changes from one reading to the next. The same number twice means that the engine
    stands still. When it goes on, it reads everything that waited at once, and v3 takes that jump for a trend.
    """

    def __init__(self):
        super().__init__()
        self.quiet_until = -math.inf

    def observe(self, now: float, kv: float | None) -> dict | None:
        quiet, known = self.quiet_until, kv is not None and math.isfinite(kv)
        if not known:
            quiet = now + QUIET_S
        elif self.readings:
            at, last = self.readings[-1]
            if gap := not 0 < now - at <= 30:
                self.__init__()
            if gap or kv == last and 0 < kv < 1:
                quiet = now + QUIET_S
        if now <= quiet:
            self.readings = []
        seen = super().observe(now, kv)
        self.quiet_until = quiet
        return seen


class OnTime(Watcher):
    """v6. Readings come every 5 s and some milliseconds late, so the one from 30 s ago is often 30.002 s old.

    v3 and v5 drop it, compare with the one 25 s ago, and still count the rise as one of 30 s: they warn late."""
    LOOK_BACK_S = core.Watcher.LOOK_BACK_S + core.TICK_S / 2


RULES.update(v5=Watcher, v6=OnTime)


def come_late(world: simulated.World, seed: int) -> simulated.World:
    """The same readings, each noted 0.5 to 10 ms after its time, as a real client does."""
    t = world.series.t + np.random.default_rng(seed).uniform(0.0005, 0.01, len(world.series.t))
    late = copy.copy(world)
    object.__setattr__(late, "series", replace(world.series, t=t))
    return late


def replay(series: core.Series, rule) -> tuple[np.ndarray, np.ndarray]:
    """(share of the cache expected in a minute, is it warning) at every reading."""
    watcher = rule()
    seen = [watcher.observe(float(t), float(kv)) or {"kv_in_60s": 0.0, "warning": False} for t, kv in zip(series.t, series.kv)]
    return np.array([one["kv_in_60s"] for one in seen], float), np.array([one["warning"] for one in seen], bool)


def score_j3(worlds: list[simulated.World]) -> dict:
    """Both live rules on the readings of J3, with the marks of docs/f4_j3_plan.md."""
    level = json.loads((evaluate.ROOT / "docs/f4_v3_fit.json").read_text(encoding="utf-8"))["kv_level"]
    rivals = {name: row for name, row in evaluate.compare(level, worlds).items() if name != "F4 v3"}
    result = {}
    for name, rule in RULES.items():
        rows, risk, event = [], [], []
        for world in worlds:
            slow, (ahead, alarms) = world.breach(TARGET_S), replay(world.series, rule)
            (calm, soon), full = core.labels(slow, evaluate.HORIZON_S), evaluate.cache_full(world.series, slow)
            row = core.score_events(alarms, slow, evaluate.MATCH_S)
            hit = np.array([lead is not None for lead in row["lead_s"]], bool)
            rows.append({**row, "cache_onsets": int(full.sum()), "cache_warned": int((full & hit).sum()), "auc": np.nan, "auc_active": np.nan})
            risk.append(ahead[calm])
            event.append(soon[calm])
        total, auc = evaluate.total(rows), core.roc_auc(np.concatenate(risk), np.concatenate(event))
        result[name] = {"verdict": j3.verdict({"F4 v3": total, **rivals}, auc), "auc_pooled": auc,
                        **{key: total[key] for key in ("cache_onsets", "cache_warned", "onsets", "warned", "useful", "false_alarms",
                                                       "precision", "median_lead_s", "useful_f1")}}
    return result


def stuck_readings(series: core.Series) -> int:
    """Readings that v5 takes for a stall. Without a stall there should be almost none, or v5 looks away too often."""
    return int(((np.diff(series.kv) == 0) & (series.kv[1:] > 0) & (series.kv[1:] < 1)).sum())


def random_episode(seed: int) -> tuple[str, simulated.World]:
    """Ten minutes on a random server with a random load: a rise, a rise that ends, a steady load, a step, calm, or a stall."""
    rng, seconds = random.Random(seed), 600.0
    kind = rng.choice(["rise"] * 3 + ["rise that ends"] * 2 + ["steady", "step", "calm"] + ["stall"] * 3)
    spread = rng.choice([0, 0.3, 0.6])

    def size(mean, most):
        return int(min(most, max(8, mean * math.exp(rng.gauss(0, spread) - spread ** 2 / 2))))

    def poisson(rate, share=lambda at: 1.0):
        at = 0.0
        while (at := at + rng.expovariate(rate)) < seconds:
            if rng.random() < share(at):
                yield at
    rows = [(at, size(300, 2000), size(150, 1900)) for at in poisson(rng.uniform(0.5, 4))]
    prompt, output = (int(math.exp(rng.uniform(math.log(low), math.log(high)))) for low, high in ((128, 2500), (200, 1500)))
    filling = 0.5 * evaluate.engine(1, 1).kv_tokens / ((prompt + output / 2) * output * 0.045)  # about the rate that fills the cache
    stall, start, length = None, 0.0, seconds
    if kind.startswith("rise"):
        rate, length = filling * rng.uniform(1, 2.5), rng.uniform(200, 550)
        start = rng.uniform(0, seconds - length)
        end = start + length * (rng.uniform(0.3, 0.7) if kind == "rise that ends" else 1)
    elif kind == "step":
        start, rate = rng.uniform(60, 300), filling * rng.uniform(0.3, 1.6)
    elif kind == "stall":
        rate, stall = filling * rng.uniform(0.02, 0.7), (rng.uniform(150, 350), rng.uniform(20, 120))
    else:
        rate = filling * rng.uniform(0.2, 0.75) if kind == "steady" else 0.0

    def share(at):
        return (start < at < end) * (at - start) / length if kind.startswith("rise") else float(at > start)
    if rate:
        rows += [(at, size(prompt, 2000), size(output, 2000)) for at in poisson(min(rate, 60), share)]
    server = evaluate.engine(rng.uniform(0.8, 1.25), rng.uniform(0.8, 1.1))
    return kind, trouble.with_stall(sorted(rows), stall, seconds, server)


def judge_episode(seed: int) -> tuple[str, dict[str, dict]]:
    kind, world = random_episode(seed)
    world = come_late(world, seed)
    full = evaluate.cache_full(world.series, world.breach(TARGET_S))
    return kind, {name: {**trouble.judge(kind, world, rule), "full": bool(len(full) and full[0])} for name, rule in RULES.items()}


def table_of_episodes(first: int, count: int) -> str:
    with Pool() as pool:
        rows = pool.map(judge_episode, range(first, first + count), chunksize=4)
    lines = ["| Load | Episodes | Breaches with a full cache | Rule | Warned 30 s or more before | Median warning | False warnings |",
             "|---|---:|---:|---|---:|---:|---:|"]
    for kind in dict.fromkeys(sorted(kind for kind, _ in rows)):
        for name in RULES:
            some = [row[name] for one, row in rows if one == kind]
            leads = [row["lead_s"] or 0 for row in some if row["full"]]
            lines.append(f"| {kind} | {len(some)} | {len(leads)} | {name} | {sum(lead >= USEFUL_S for lead in leads)} | "
                         f"{f'{np.median(leads):.0f} s' if leads else '-'} | {sum(row['false'] for row in some)} |")
    return "\n".join(lines)


def plan() -> str:
    """What the simulator expects of J3 and of forecast.trouble, with readings that come late."""
    lines = ["| Server | Rule | J3 | J3: full-cache breaches warned | J3: false warnings | Rises warned in time | Slow rise | Calm | Stall | "
             "False after a stall | Rises: median warning |", "|---|---|---|---:|---:|---:|---|---|---|---:|---:|"]
    for server, speed in SERVERS.items():
        engine = evaluate.engine(*speed)
        replayed = score_j3([come_late(simulated.run([(*request, "") for request in episode["requests"]], engine), episode["id"])
                             for episode in j3.read_plan()])
        worlds = [come_late(trouble.predict(number, engine), number) for number in range(len(trouble.EPISODES))]
        for name, rule in RULES.items():
            one, two = replayed[name], trouble.score([trouble.judge(kind, world, rule) for (kind, *_), world in zip(trouble.EPISODES, worlds)])
            lines.append(f"| {server} | {name} | {one['verdict']} | {one['cache_warned']} of {one['cache_onsets']} | {one['false_alarms']} | "
                         f"{two['warned_in_time']} of {two['rises_with_breach']} | {two['slow rise']} | {two['calm']} | {two['stall']} | "
                         f"{two['false_warnings']['stall']} | {median_lead(two):.0f} s |")
    return "\n".join(lines)


def better(rows: dict[str, tuple[int, int]]) -> bool:
    """rule -> (breaches warned in time, false warnings). v5 may lose nothing, and has to save something."""
    return rows["v5"][0] >= rows["v3"][0] and rows["v5"][1] < rows["v3"][1]


def median_lead(result: dict) -> float:
    """Seconds of warning before the rises that broke the target; 0 for one without a warning."""
    leads = [row["lead_s"] or 0 for row in result["episodes"] if row["kind"] == "rise" and row["breach_s"] is not None]
    return float(np.median(leads)) if leads else 0.0


def repaired(results: dict[str, dict]) -> str:
    """Is v6 better than v3, the rule that runs live today? From the scores of forecast.trouble."""
    old, new = results["v3"], results["v6"]
    if old["slow rise"] == "NO VERDICT":
        return "NO VERDICT"
    false = [sum(row["false_warnings"].values()) for row in (old, new)]
    return "PASS" if (new["warned_in_time"] >= old["warned_in_time"] and median_lead(new) > median_lead(old) + 1
                      and false[1] <= false[0]) else "FAIL"


def score_trouble(out: Path) -> dict:
    result = {name: trouble.score_folder(out, rule) for name, rule in RULES.items()}
    keys = ("slow rise", "calm", "stall", "rises_with_breach", "warned_in_time", "false_warnings")
    return {**{name: {**{key: row[key] for key in keys}, "median_lead_s": median_lead(row)} for name, row in result.items()},
            "v6 repairs v3": repaired(result),
            "stuck readings without a stall": {str(number): stuck_readings(world.series) for number, world in trouble.load(out).items()
                                               if trouble.EPISODES[number][0] != "stall"},
            "v5 is better": better({name: (row["warned_in_time"], sum(row["false_warnings"].values())) for name, row in result.items()})}


def score_worst_case(out: Path) -> dict:
    events = json.loads((out / "events.json").read_text(encoding="utf-8"))
    logs = [worst_case.lines(out / name) for name in ("gateway.jsonl", "kv.jsonl")]
    result = {}
    for name, rule in RULES.items():
        answer = worst_case.judge(events, *logs, rule)
        result[name] = {**{key.removeprefix("v3 "): value for key, value in answer.items() if key.startswith("v3 ")},
                        "warnings": {kind: [entry["warnings"] for entry in entries] for kind, entries in answer["events"].items()}}
    return result


def main(argv=None) -> int:
    parser = ArgumentParser(description=__doc__.splitlines()[0])
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--plan", action="store_true")
    action.add_argument("--episodes", nargs=2, type=int, metavar=("SEED", "COUNT"))
    for name in ("--j3", "--trouble", "--worst-case"):
        action.add_argument(name, type=Path, metavar="DIR")
    args = parser.parse_args(argv)
    if args.plan:
        print(plan())
    elif args.episodes:
        print(table_of_episodes(*args.episodes))
    else:
        if args.j3:
            j3.score(args.j3, j3.read_plan())  # refuses a run that is not valid
            worlds = j3.load(args.j3)
            result = {**score_j3(worlds), "stuck readings": sum(stuck_readings(world.series) for world in worlds)}
        else:
            result = score_trouble(args.trouble) if args.trouble else score_worst_case(args.worst_case)
        print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
