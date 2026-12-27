"""Compare F4 v3 with simple rules on simulated worlds. See docs/f4_v3.md for the frozen plan."""
from __future__ import annotations

from argparse import ArgumentParser
import csv
from dataclasses import replace
import json
from multiprocessing import Pool
from pathlib import Path

import numpy as np

from forecast import core
from forecast.simulated import DAY_S, World, run, traffic

ROOT = Path(__file__).resolve().parents[1]
TARGET_S = 3.0      # the tightest TTFT p95 target in configs/slos.yaml
HORIZON_S = 60.0    # the risk is "a new breach starts within a minute"
MATCH_S = 120.0     # an alarm is right if the breach starts within two minutes
USEFUL_S = 30.0     # a shorter warning is too late for a person or a limiter to act on
ACTIVE_KV = 0.10    # an idle server is trivially safe, so AUC is also reported without it
FIT_DAYS, SPEED = (0, 20), 4.0
# (traffic speed relative to SPEED, seconds per step, size of the KV cache), relative to the DGX model
FIT_WORLDS = ((.75, 1, 1), (1, 1, 1), (1.25, 1, 1), (1, 1.3, 1), (1, .8, 1), (1, 1, .68), (.75, 1, .8), (1.5, .8, 1.3))
BLIND_WORLDS = ((.75, 1, 1), (1, 1, 1), (1.25, 1, 1), (1, 1.15, .85))
BLIND_DAYS = 30
SMALL_CACHES = (.5, .35, .25)  # third test: other jobs hold part of the GPU memory


def engine(step: float, cache: float):
    from enginesim import Engine
    base = Engine()
    costs = {name: value * step for name, value in vars(base).items() if name.endswith("_s") and isinstance(value, float)}
    return replace(base, **costs, kv_tokens=int(base.kv_tokens * cache))


def cache_full(series: core.Series, slow: np.ndarray) -> np.ndarray:
    """Per breach: did the cache fill up between 10 s before and a minute after its start? Only those can F4 v3 see."""
    kv = np.nan_to_num(series.kv)
    return np.array([kv[max(onset - 2, 0):onset + 13].max() >= 0.95 for onset in core.onsets(slow)], bool)


def rules(series: core.Series, target: float, kv_level: float) -> dict[str, tuple[np.ndarray, float, float]]:
    """name -> (score per tick, on, off) of F4 v3 and the simple rules it has to beat."""
    ttft = np.nan_to_num(series.ttft_p95)
    return {"F4 v3": (core.projected_kv(series), core.ON, core.OFF),
            f"KV cache above {kv_level:.0%}": (np.nan_to_num(series.kv), kv_level, kv_level * 0.7),
            "8 requests waiting": (np.nan_to_num(series.waiting), 8, 5.6),
            "TTFT trend": (ttft + 2 * core._rise(ttft, 30), target, target * 0.7)}


def compare(kv_level: float, worlds: list[World], target: float = TARGET_S) -> dict[str, dict]:
    parts: dict[str, list] = {}
    for world in worlds:
        slow = world.breach(target)
        calm, event = core.labels(slow, HORIZON_S)
        active = calm & (np.nan_to_num(world.series.kv) > ACTIVE_KV)
        full = cache_full(world.series, slow)
        for name, (score, on, off) in rules(world.series, target, kv_level).items():
            alarms = core.alarm(score, on, off)
            row = core.score_events(alarms, slow, MATCH_S)
            hit = np.array([lead is not None for lead in row["lead_s"]], bool)
            parts.setdefault(name, []).append({
                **row, "cache_onsets": int(full.sum()), "cache_warned": int((full & hit).sum()), "auc": core.roc_auc(score[calm], event[calm]),
                "auc_active": core.roc_auc(score[active], event[active])})
    return {name: total(rows) for name, rows in parts.items()}


def mean(values: list[float]) -> float | None:
    known = [value for value in values if np.isfinite(value)]
    return float(np.mean(known)) if known else None


def total(rows: list[dict]) -> dict:
    count = {key: sum(row[key] for row in rows) for key in ("onsets", "warned", "cache_onsets", "cache_warned", "false_alarms", "days")}
    leads = [lead for row in rows for lead in row["lead_s"] if lead is not None]
    warned, useful = count["warned"], sum(lead >= USEFUL_S for lead in leads)
    alarms = warned + count["false_alarms"]
    return {**count, "recall": warned / max(count["onsets"], 1), "precision": warned / max(alarms, 1),
            "median_lead_s": float(np.median(leads)) if leads else None, "useful": useful,
            "useful_f1": 2 * useful / max(count["onsets"] + alarms, 1),  # only warnings of 30 s or more count as right
            "auc": mean([row["auc"] for row in rows]),
            "auc_active": mean([row["auc_active"] for row in rows]),
            "by_world": [f"{r['warned']}/{r['onsets']}, {r['false_alarms']} false" for r in rows]}


def tune_kv(worlds: list[World], target: float = TARGET_S) -> float:
    """The best plain KV threshold on the fit worlds: the fairest rival."""
    def f1(level):
        return total([{**core.score_events(core.alarm(w.series.kv, level, level * 0.7), w.breach(target), MATCH_S),
                       "cache_onsets": 0, "cache_warned": 0, "auc": 0, "auc_active": 0} for w in worlds])["useful_f1"]
    return max((round(float(level), 2) for level in np.arange(0.35, 1, 0.05)), key=f1)


def read_blind(path: Path, first_day: int = 0, days: int = BLIND_DAYS):
    """`days` days of another BurstGPT file, with the exclusions of configs/burstgpt_split.yaml."""
    from types import SimpleNamespace
    rows, origin = [], None
    with path.open(encoding="utf-8", newline="") as file:
        for row in csv.DictReader(file):
            at, output = int(float(row["Timestamp"])), int(row["Response tokens"])
            origin = at + first_day * DAY_S if origin is None else origin
            if not 0 <= at - origin < days * DAY_S or output == 0 or int(row["Total tokens"]) > 4096:
                continue
            rows.append(SimpleNamespace(timestamp=at - origin, request_tokens=int(row["Request tokens"]),
                                        response_tokens=output, group=f"{row['Model']}-{row['Log Type']}"))
    return rows


def tokens_per_day(rows, days: float) -> float:
    return sum(row.request_tokens + row.response_tokens for row in rows) / days


_ROWS: list = []


def _world(job) -> World:
    days, speed, seed, step, cache = job
    return run(traffic(_ROWS, days, speed, seed), engine(step, cache))


def busy_speed(rows, start: float, workers: int, cache: float = 1, breaches: int = 20) -> float:
    """The lowest speed, in steps of 1.25, with enough breaches to judge a forecast. It looks at no alarm."""
    speeds = [start * 1.25 ** step for step in range(12)]
    for at in range(0, len(speeds), workers):
        group = speeds[at:at + workers]
        worlds = simulate_all(rows, [((0, BLIND_DAYS), speed, 2000, 1, cache) for speed in group], workers)
        for speed, world in zip(group, worlds):
            if len(core.onsets(world.breach(TARGET_S))) >= breaches:
                return speed
    raise ValueError("no speed gives enough breaches")


def simulate_all(rows, jobs, workers: int) -> list[World]:
    global _ROWS
    _ROWS = rows
    with Pool(workers, maxtasksperchild=1) as pool:  # `fork` shares the rows
        return pool.map(_world, jobs, chunksize=1)


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("fit", "blind"))
    parser.add_argument("--data", type=Path, default=ROOT / "data/BurstGPT_1.csv")
    parser.add_argument("--blind", type=Path, help="a BurstGPT file that nobody has looked at")
    parser.add_argument("--from-day", type=int, default=0)
    parser.add_argument("--busy", action="store_true", help="raise the speed until there are 20 breaches (plan, second test)")
    parser.add_argument("--small-cache", action="store_true", help="servers with half of the KV cache or less (plan, third test)")
    parser.add_argument("--fit", type=Path, default=ROOT / "docs/f4_v3_fit.json", help="output of the fit step")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    from twinpipe.burstgpt import load
    config = ROOT / "configs/burstgpt_split.yaml"
    fit_rows = load(args.data, config).rows
    if args.step == "fit":
        jobs = [(FIT_DAYS, SPEED * speed, seed, step, cache) for seed, (speed, step, cache) in enumerate(FIT_WORLDS)]
        worlds = simulate_all(fit_rows, jobs, args.workers)
        level = tune_kv(worlds)
        result = {"kv_level": level, "fit": compare(level, worlds)}
    else:
        level = json.loads(args.fit.read_text(encoding="utf-8"))["kv_level"]
        rows = read_blind(args.blind, args.from_day)
        # Same mean load as the fit file at the same relative speed, decided before the file was opened.
        speed = SPEED * tokens_per_day(fit_rows, 47) / tokens_per_day(rows, BLIND_DAYS)
        if args.small_cache:
            jobs = []
            for seed, cache in enumerate(SMALL_CACHES):
                jobs.append(((0, BLIND_DAYS), busy_speed(rows, SPEED, args.workers, cache), 3000 + seed, 1, cache))
        elif args.busy:
            speed = busy_speed(rows, speed, args.workers)
        jobs = jobs if args.small_cache else [((0, BLIND_DAYS), speed * relative, 1000 + seed, step, cache)
                for seed, (relative, step, cache) in enumerate(BLIND_WORLDS)]
        worlds = simulate_all(rows, jobs, args.workers)
        result = {"speeds": [job[1] for job in jobs], "blind": compare(level, worlds)}
    text = json.dumps(result, indent=1)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    for name, row in result[args.step].items():
        print(f"{name:22} warned {row['warned']}/{row['onsets']} false {row['false_alarms']} precision {row['precision']:.2f} "
              f"useful {row['useful']} useful F1 {row['useful_f1']:.2f} lead {row['median_lead_s']} s AUC {row['auc']} active {row['auc_active']} cache full: {row['cache_warned']}/{row['cache_onsets']}")


if __name__ == "__main__":
    main()
