"""F4 v4 candidate: say at the moment a request arrives that it cannot meet the first-token target.

A burst of prompts could not be forecast (docs/f4_v4.md). But once it is there, much of the wait is known before anyone has
waited: the server reads prompts in order of arrival, so a request waits for every token that came earlier and is still unread.
The Gateway knows those tokens. If even the server's best reading speed cannot get through them in time, the target will be
missed. That is seconds of warning: enough for a limiter, not for a person. F4 v3 covers the other case, a cache that fills.

  python -m forecast.burst sim                                       # SIMULATED traffic of the opened BurstGPT files
  python -m forecast.burst dgx                                       # the committed DGX logs of 18 December 2026, MEASURED
  python -m forecast.burst j6 <output>/coalitions/f3_cases.jsonl     # after J6, once; plan and pass marks in docs/f4_v4.md
"""
from __future__ import annotations

from argparse import ArgumentParser
import json
from multiprocessing import Pool
from pathlib import Path

import numpy as np

from forecast import core, evaluate, simulated

SECONDS_PER_TOKEN = 5e-5  # best case for Qwen3-32B-FP8 on one B200: full steps of 8,192 tokens, nothing else running
QUIET_S = 300.0
FILE_2_SPEED = 20.9  # the speed of the second blind test of v3
MIN_SLOW = 1000           # fewer slow requests than this in J6 say nothing
RIGHT, FOUND, BURSTS = 0.95, 0.70, 0.70


def unread(arrival: np.ndarray, ttft: np.ndarray, prompt: np.ndarray) -> np.ndarray:
    """Prompt tokens at the server without a first token when each request arrives, its own included. Sorted by arrival."""
    first = np.where(np.isfinite(ttft), arrival + ttft, np.inf)
    order = np.argsort(first, kind="stable")
    done = np.r_[0, np.cumsum(prompt[order])]
    return np.cumsum(prompt) - done[np.searchsorted(first[order], arrival, "right")]


class Backlog:
    """The same sum for a live Gateway."""

    def __init__(self, seconds_per_token: float = SECONDS_PER_TOKEN):
        self.cost, self.tokens = seconds_per_token, {}

    def arrive(self, request, prompt: int) -> float:
        """Expected seconds until this request's first token."""
        self.tokens[request] = prompt
        return sum(self.tokens.values()) * self.cost

    def leave(self, request) -> None:
        """Its first token was sent, or it ended without one."""
        self.tokens.pop(request, None)


def ordered(arrival, ttft, prompt):
    order = np.argsort(arrival, kind="stable")
    return tuple(np.asarray(value, float)[order] for value in (arrival, ttft, prompt))


def first_wave(arrival: np.ndarray, slow: np.ndarray, target: float) -> np.ndarray:
    """Requests that came when nobody could have seen a missed target yet, or not for five minutes.

    Later ones do not count: during a long overload "the last one was slow, so the next one will be" is right 99% of the time."""
    seen = arrival[slow] + target
    if not len(seen):
        return np.ones(len(arrival), bool)
    count = np.searchsorted(seen, arrival, "right")
    return (count == 0) | (arrival - seen[np.maximum(count - 1, 0)] > QUIET_S)


def score(run, flag: np.ndarray, target: float) -> dict:
    """A burst is a wave of slow requests after a quiet time. It is caught if a request in it was flagged on arrival."""
    arrival, ttft, _ = run
    slow = ~(ttft <= target)  # never answered counts as slow
    early = first_wave(arrival, slow, target)
    bad, flags = arrival[slow & early], arrival[flag & early]
    waves = bad[np.diff(bad, prepend=-np.inf) > QUIET_S]
    warned = flags[np.diff(flags, prepend=-np.inf) > QUIET_S]
    return {"requests": int(early.sum()), "slow": len(bad), "flagged": len(flags), "hit": int((slow & flag & early).sum()),
            "bursts": len(waves), "caught": sum(bool(((flags >= at) & (flags < at + target)).any()) for at in waves),
            "false_warnings": sum(not ((bad >= at) & (bad <= at + 60)).any() for at in warned)}


def total(rows: list[dict]) -> dict:
    out = {key: sum(row[key] for row in rows) for key in rows[0]}
    return {**out, "right": out["hit"] / out["flagged"] if out["flagged"] else None,
            "found": out["hit"] / out["slow"] if out["slow"] else None}


def judge(runs, target: float = evaluate.TARGET_S) -> dict:
    """runs: (arrival, ttft, prompt), each sorted by arrival."""
    return total([score(run, unread(*run) * SECONDS_PER_TOKEN > target, target) for run in runs])


_ROWS: list = []


def _world(job):
    days, speed, seed, step, cache = job
    requests = simulated.traffic(_ROWS, days, speed, seed)
    world = simulated.run(requests, evaluate.engine(step, cache))
    return ordered(world.arrival, world.ttft, [request[1] for request in requests])


def simulate(rows, jobs, workers):
    global _ROWS
    _ROWS = rows
    with Pool(workers, maxtasksperchild=1) as pool:
        return pool.map(_world, jobs, chunksize=1)


def dgx_runs():
    """The 54 bursts of 18 December 2026 with distinct prompts, half of them with one tenant capped. TTFT is measured."""
    from zipfile import ZipFile
    runs = {}
    for path in sorted((evaluate.ROOT / "docs/evidence/dgx_fairness_distinct/raw").glob("*.zip")):
        with ZipFile(path) as archive:
            for name in sorted(n for n in archive.namelist() if n.endswith("/gateway.jsonl")):
                rows = [json.loads(line) for line in archive.read(name).splitlines()]
                rows = sorted((r["ts_start"], r["ttft_s"], r["prompt_tokens"]) for r in rows if r["status"] == "ok")
                table = np.array(rows, float)
                for part in np.split(table, np.flatnonzero(np.diff(table[:, 0]) > 2.5) + 1):
                    runs.setdefault(name.split("/")[-2], []).append((part[:, 0] - part[0, 0], part[:, 1], part[:, 2]))
    return runs


def j6_runs(path: Path) -> list:
    """Every trial of J6 except the four pause cases: nothing at the Gateway can know that a server is about to stop."""
    if json.loads((path.parents[1] / "manifest.json").read_text(encoding="utf-8"))["status"] != "completed":
        raise ValueError("INVALID J6 run: its manifest is not completed, nothing is scored")
    runs = []
    for line in path.read_text(encoding="utf-8").splitlines():
        trial = json.loads(line)
        if not trial["case"].startswith("pause"):
            rows = trial["rows"]
            runs.append(ordered([r["arrival"] for r in rows], [np.nan if r["ttft"] is None else r["ttft"] for r in rows],
                                [r["prompt"] for r in rows]))
    return runs


def counting_requests(runs, target: float = evaluate.TARGET_S) -> float:
    """The rule to beat: flag when more than N requests are unread. The share it finds with the best N of these same runs."""
    counts = [unread(arrival, ttft, np.ones(len(arrival))) for arrival, ttft, _ in runs]
    found = [0.0]
    for level in np.unique(np.quantile(np.concatenate(counts), np.linspace(0.3, 0.999, 40))):
        row = total([score(run, count > level, target) for run, count in zip(runs, counts)])
        if (row["right"] or 0) >= RIGHT:
            found.append(row["found"])
    return max(found)


def verdict(row: dict, rival: float) -> str:
    """The pass marks of docs/f4_v4.md, set before J6 was run."""
    if row["slow"] < MIN_SLOW:
        return "NO VERDICT"
    passed = ((row["right"] or 0) >= RIGHT and row["found"] >= FOUND and row["caught"] >= BURSTS * row["bursts"]
              and row["found"] > rival)
    return "PASS" if passed else "FAIL"


def main(argv=None):
    parser = ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("step", choices=("sim", "dgx", "j6"))
    parser.add_argument("log", type=Path, nargs="?")
    parser.add_argument("--data", type=Path, default=evaluate.ROOT / "data")
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args(argv)
    if args.step == "sim":
        from twinpipe.burstgpt import load
        fit = load(args.data / "BurstGPT_1.csv", evaluate.ROOT / "configs/burstgpt_split.yaml").rows  # never the held-out part
        result = {}
        jobs = [(evaluate.SPEED * speed, seed, 1, cache) for seed, (speed, step, cache) in enumerate(evaluate.FIT_WORLDS) if step == 1]
        result["file 1, days 0 to 47"] = judge(simulate(fit, [((0, 47), *job) for job in jobs], args.workers))
        rows = evaluate.read_blind(args.data / "BurstGPT_2.csv", 30)
        result["file 2, days 30 to 60"] = judge(simulate(rows, [((0, 30), FILE_2_SPEED * speed, 1000 + seed, 1, 1)
                                                                for seed, speed in enumerate((.75, 1, 1.25))], args.workers))
        rows = evaluate.read_blind(args.data / "BurstGPT_3.csv")
        result["file 3, days 0 to 30"] = judge(simulate(rows, [((0, 30), evaluate.SPEED, 3000 + seed, 1, cache)
                                                               for seed, cache in enumerate(evaluate.SMALL_CACHES)], args.workers))
    elif args.step == "dgx":
        result = {name: judge(runs) for name, runs in dgx_runs().items()}
    else:
        runs = j6_runs(args.log)
        result, rival = judge(runs), counting_requests(runs)
        result = {"verdict": verdict(result, rival), **result, "found_by_counting_requests": rival}
    print(json.dumps(result, indent=1))


if __name__ == "__main__":
    main()
