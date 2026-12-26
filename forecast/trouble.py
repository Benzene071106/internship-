"""F4 v3 on real vLLM: load that rises slowly to overload, and calm or stalled servers where it must stay quiet.

Plan, predictions and pass marks: docs/evidence/f4_trouble_prereg.md. J3 replays bursty public traffic; this covers what J3 does not.

  python -m forecast.trouble --plan                                                  # the predictions, SIMULATED
  python -m forecast.trouble --rehearse --out DIR                                    # laptop, about two minutes, scores nothing
  python -m forecast.trouble --base URL --model NAME --pid PID --vllm-log FILE --out DIR    # DGX, about 70 minutes
  python -m forecast.trouble --score DIR                                             # once

A stopped measurement goes on with the missing episodes if --resume is added.
It pauses and resumes only the server with that PID. If it is killed itself, a second process resumes the server.
"""
from __future__ import annotations

from argparse import ArgumentParser
import asyncio
from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import random
import signal
import subprocess
import sys
from tempfile import mkdtemp
import time
from typing import NamedTuple
from urllib.parse import urlsplit

import numpy as np

from forecast import core, j3, simulated
from forecast.burst import RIGHT, SECONDS_PER_TOKEN, ordered, unread
from scripts.gpu_parts import missing, part, require_idle_gpu

SECONDS, TARGET_S = 300.0, 3.0
STALL_AT, STALL_S = 120.0, 90.0
AFTER_S = 5.0             # wait this long for the last first tokens, then cut what still runs
CHAT, CHAT_RATE = (300, 128), 2.0
BUSY = (512, 1500), 1.5   # fills about a third of the cache and stays there
# (kind, shape of the extra requests, their rate per second). In a rise the rate grows evenly from 0 to that.
EPISODES = [("rise", (512, 1500), 6.0), ("rise", (1024, 1024), 4.0), ("rise", (1024, 1024), 6.0), ("rise", (256, 2000), 6.5),
            ("rise", (2048, 512), 4.0), ("rise", (1500, 700), 4.0),
            ("rise that ends", (512, 1500), 6.0), ("rise that ends", (1024, 1024), 6.0),
            ("calm", None, 0.0), ("calm", *BUSY),
            ("stall", None, 0.0), ("stall", *BUSY), ("stall", (1024, 1024), 1.5)]
RISE_ENDS = 180.0
REHEARSED = (8, 10)
USEFUL_S, SOON_S = 30.0, 120.0
MIN_BREACHES, WARNED, FAILED = 4, 0.8, 0.01
MIN_FLAGS = 50
FOLDER = "episode-{:02d}"


def requests(number: int) -> list[tuple[float, int, int]]:
    """(time, prompt, output): two chats a second, and what the episode adds."""
    kind, shape, rate = EPISODES[number]
    rng = random.Random(9100 + number)

    def poisson(rate):
        at = 0.0
        while (at := at + rng.expovariate(rate)) < SECONDS:
            yield at
    rows = [(at, *CHAT) for at in poisson(CHAT_RATE)]
    if kind.startswith("rise"):
        # A constant rate, thinned, gives a rate that grows evenly.
        rows += [(at, *shape) for at in poisson(rate) if rng.random() < at / SECONDS and (kind == "rise" or at < RISE_ENDS)]
    elif rate:
        rows += [(at, *shape) for at in poisson(rate)]
    return sorted(rows)


class Case(NamedTuple):
    kind: str
    rows: list[tuple[float, int, int]]
    stall: tuple[float, float] | None  # (start, length)


def first_round() -> list[Case]:
    return [Case(kind, requests(number), (STALL_AT, STALL_S) if kind == "stall" else None) for number, (kind, *_) in enumerate(EPISODES)]


def order() -> list[int]:
    numbers = list(range(len(EPISODES)))
    random.Random(72).shuffle(numbers)
    return numbers


def warning_starts(readings, rule=core.Watcher) -> list[float]:
    """When the live rule would have started to warn, from (time, share of the cache or None)."""
    watcher, before, starts = rule(), False, []
    for t, kv in readings:
        seen = watcher.observe(t, kv)
        now = bool(seen and seen["warning"])
        if now and not before:
            starts.append(float(t))
        before = now
    return starts


def judge(kind: str, world: simulated.World, rule=core.Watcher) -> dict:
    """A warning is right if a breach starts, or the cache is full, within two minutes."""
    t, kv = world.series.t, world.series.kv
    breaches = t[core.onsets(world.breach(TARGET_S))]
    starts, first = warning_starts(zip(t.tolist(), kv.tolist()), rule), float(breaches[0]) if len(breaches) else None
    trouble = np.r_[breaches, t[kv >= 0.95]]
    early = [first - start for start in starts if 0 < first - start <= SOON_S] if first is not None else []
    arrival, ttft, prompt = ordered(world.arrival, world.ttft, world.prompt)
    flagged, late = unread(arrival, ttft, prompt) * SECONDS_PER_TOKEN > TARGET_S, ~(ttft <= TARGET_S)
    return {"kind": kind, "peak_kv": float(np.nanmax(kv)), "breach_s": first, "warnings_s": starts, "lead_s": max(early, default=None),
            "false": sum(not ((trouble >= start) & (trouble <= start + SOON_S)).any() for start in starts),
            "v4": {"late": int(late.sum()), "flagged": int(flagged.sum()), "right": int((flagged & late).sum())}}


def score(rows: list[dict]) -> dict:
    """Four answers, with the pass marks of docs/evidence/f4_trouble_prereg.md. Never warning has a benefit of 0."""
    rises = [row for row in rows if row["kind"] == "rise" and row["breach_s"] is not None]
    warned = sum((row["lead_s"] or 0) >= USEFUL_S for row in rises)

    def false(*kinds):
        return sum(row["false"] for row in rows if row["kind"] in kinds)

    def flags(key, *kinds):
        return sum(row["v4"][key] for row in rows if row["kind"] in kinds)
    benefit = warned - false("rise", "rise that ends")
    flagged, right = flags("flagged", "stall"), flags("right", "stall")
    return {"slow rise": "NO VERDICT" if len(rises) < MIN_BREACHES else
                         "PASS" if warned >= WARNED * len(rises) and benefit > 0 else "FAIL",
            "calm": "FAIL" if false("calm") or flags("flagged", "calm") else "PASS",
            "stall": "FAIL" if false("stall") else "PASS",
            "burst flag in a stall": "NO VERDICT" if flagged < MIN_FLAGS else "PASS" if right >= RIGHT * flagged else "FAIL",
            "rises_with_breach": len(rises), "warned_in_time": warned, "benefit_over_never_warning": benefit,
            "false_warnings": {kind: false(kind) for kind in dict.fromkeys(row["kind"] for row in rows)},
            "flagged_in_stalls": flagged, "right_in_stalls": right, "late_in_stalls": flags("late", "stall"), "episodes": rows}


class World(simulated.World):
    """With the prompt sizes, for the burst flag."""

    def __init__(self, series, arrival, ttft, prompt):
        super().__init__(series, arrival, ttft)
        object.__setattr__(self, "prompt", prompt)


def with_stall(rows: list[tuple[float, int, int]], stall: tuple[float, float] | None, seconds: float, engine=None) -> World:
    """The simulated server. A stall (start, length) stops its clock: what arrives meanwhile is seen when it goes on."""
    begin, length = stall or (math.inf, 0.0)

    def server_time(at):
        return at if at <= begin else max(begin, at - length)

    def wall(at):
        return np.where(at > begin, at + length, at)
    world = simulated.run([(server_time(at), prompt, output, "") for at, prompt, output in rows], engine)
    arrival = np.array([row[0] for row in rows])
    ttft = wall(world.arrival + world.ttft) - arrival
    t = np.arange(1, int(seconds / core.TICK_S) + 1) * core.TICK_S
    # The scrape a stalled server answers is the last one before the stall.
    seen = np.searchsorted(world.series.t, [server_time(at) for at in t], "right") - 1
    kv = np.where(seen >= 0, world.series.kv[seen], 0.0)
    nothing = np.full(len(t), np.nan)
    return World(core.Series(t, kv, nothing, nothing, nothing, nothing), arrival, ttft, np.array([row[1] for row in rows], float))


def predict(number: int, engine=None) -> World:
    return with_stall(requests(number), (STALL_AT, STALL_S) if EPISODES[number][0] == "stall" else None, SECONDS, engine)


@contextmanager
def paused(pid: int, longest: float):
    """Stop the engine but not the API server, as in a GPU hang. A helper resumes it if this process dies."""
    from stress.scorecard_gpu import descendants
    pids = descendants(pid) or [pid]
    helper = subprocess.Popen(["sh", "-c", f"sleep {longest + 30:.0f}; kill -CONT {' '.join(map(str, pids))}"], start_new_session=True)
    try:
        for one in pids:
            os.kill(one, signal.SIGSTOP)
        yield
    finally:
        for one in pids:
            try:
                os.kill(one, signal.SIGCONT)
            except ProcessLookupError:
                pass
        os.killpg(helper.pid, signal.SIGKILL)
        helper.wait()


async def measure(base: str, model: str, pid: int, out: Path, numbers: list[int], scale: float = 1.0, check_gpu: bool = True,
                  cases: list[Case] | None = None) -> None:
    """The episodes that `out` does not have yet. Every request goes out at its time, whatever the server does.

    `scale` below 1 shortens everything for a rehearsal."""
    import aiohttp
    from b200.loadtest import GAUGE, fetch_metrics, scalar
    clock, tick, cases = time.perf_counter, core.TICK_S * scale, cases or first_round()

    async def send(session, number, index, row, start, file):
        at, prompt, output = row
        await asyncio.sleep(max(0, start + at * scale - clock()))
        words = random.Random(number * 100_003 + index)
        output = max(1, round(output * scale))
        body = {"model": model, "prompt": [words.randint(1000, 30000) for _ in range(prompt)], "max_tokens": output, "min_tokens": output,
                "ignore_eos": True, "temperature": 0.0, "stream": True, "cache_salt": f"trouble-{os.getpid()}-{number}-{index}"}
        sent, ttft, error = clock(), None, None
        try:
            async with session.post(base + "/v1/completions", json=body) as response:
                response.raise_for_status()
                async for line in response.content:
                    if line.startswith(b"data:"):
                        ttft = clock() - sent
                        break
                async for _ in response.content.iter_any():  # the rest only has to be taken off the wire
                    pass
                if ttft is None:
                    error = "empty"
        except asyncio.CancelledError:
            error = "cut"
        except (aiohttp.ClientError, TimeoutError, ValueError) as problem:
            error = type(problem).__name__
        file.write(json.dumps({"episode": number, "sent_s": (sent - start) / scale, "ttft_s": None if ttft is None else ttft / scale,
                               "prompt": prompt, "output": output, "error": error}) + "\n")

    async def gauges(session):
        metrics = await fetch_metrics(session, base) or {}
        return {name: scalar(metrics, GAUGE[name]) for name in ("kv", "running", "waiting")}

    async def watch(session, number, start, file):
        for count in range(1, int(SECONDS / core.TICK_S) + 1):
            await asyncio.sleep(max(0, start + count * tick - clock()))
            values = await gauges(session)
            file.write(json.dumps({"episode": number, "t": (clock() - start) / scale,
                                   **{name: value if math.isfinite(value) else None for name, value in values.items()}}) + "\n")
            file.flush()

    async def stall(start, begin, length):
        await asyncio.sleep(max(0, start + begin * scale - clock()))
        with paused(pid, length * scale):
            await asyncio.sleep(length * scale)

    async def idle(session):
        for _ in range(300):
            values = await gauges(session)
            if values["running"] == values["waiting"] == 0:
                if check_gpu:
                    await require_idle_gpu()
                return
            await asyncio.sleep(1)
        raise RuntimeError("the server did not become idle within five minutes")

    async def episode(session, number, folder):
        with (folder / "requests.jsonl").open("w", encoding="utf-8") as sent, (folder / "scrapes.jsonl").open("w", encoding="utf-8") as seen:
            start = clock() + 0.2
            tasks = [asyncio.create_task(send(session, number, index, row, start, sent)) for index, row in enumerate(cases[number].rows)]
            try:
                await asyncio.gather(watch(session, number, start, seen), *([stall(start, *cases[number].stall)] if cases[number].stall else []))
                await asyncio.sleep(AFTER_S * scale)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    limits = {"timeout": aiohttp.ClientTimeout(total=900), "connector": aiohttp.TCPConnector(limit=0)}
    left = missing(out, [FOLDER.format(number) for number in numbers])
    async with aiohttp.ClientSession(**limits) as session:
        await idle(session)
        for number in numbers:
            if FOLDER.format(number) in left:
                with part(out, FOLDER.format(number)) as folder:
                    await episode(session, number, folder)
                    await idle(session)  # An episode does not count if the server died in it or somebody else came.
                print(f"episode {number}: {cases[number].kind} done", flush=True)


def load(out: Path, cases: list[Case] | None = None) -> dict[int, World]:
    worlds, everything, cases = {}, [], cases or first_round()
    for number, case in enumerate(cases):
        if not (folder := out / FOLDER.format(number)).exists():
            continue
        rows = [json.loads(line) for line in (folder / "requests.jsonl").read_text(encoding="utf-8").splitlines()]
        if len(rows) != len(case.rows):
            raise ValueError(f"requests are missing in episode {number}: nothing is scored")
        (world,) = j3.load(folder)
        worlds[number] = World(world.series, world.arrival, world.ttft, np.array([row["prompt"] for row in rows], float))
        everything += rows
    if (failed := sum(row["error"] not in (None, "cut") for row in everything)) > FAILED * len(everything):
        raise ValueError(f"INVALID: {failed} of {len(everything)} requests failed")
    for number, world in worlds.items():
        if cases[number].stall:
            (begin, length), first = cases[number].stall, world.arrival + world.ttft
            if ((first > begin + 5) & (first < begin + length - 1)).any():
                raise ValueError(f"INVALID: the server went on during the stall of episode {number}")
        if np.isfinite(world.series.kv).mean() < 0.6 or len(world.series.t) != int(SECONDS / core.TICK_S):
            raise ValueError(f"INVALID: the cache was not read often enough in episode {number}")
    return worlds


def measured(out: Path, cases: list[Case] | None = None) -> dict[int, World]:
    """All episodes of a run that is complete and came from vLLM."""
    if not (out / "result.json").is_file():
        raise ValueError("the measurement is not complete: nothing is scored")
    if json.loads((out / "result.json").read_text(encoding="utf-8"))["source"] != "vLLM":
        raise ValueError("a rehearsal is not scored")
    worlds = load(out, cases)
    if sorted(worlds) != list(range(len(cases or EPISODES))):
        raise ValueError("episodes are missing: nothing is scored")
    return worlds


def score_folder(out: Path, rule=core.Watcher) -> dict:
    worlds = measured(out)
    return score([judge(EPISODES[number][0], worlds[number], rule) for number in sorted(worlds)])


async def interruptible(work) -> None:
    """`kill <PID>` must also resume the server."""
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    await work


async def rehearse(out: Path, scale: float = 0.1, numbers: list[int] | None = None, cases: list[Case] | None = None) -> None:
    """The stand-in for vLLM and a tenth of the time: one calm episode and one with a stall."""
    folder = Path(mkdtemp(prefix="fake-vllm-"))
    from scripts.drills import port
    server = subprocess.Popen([sys.executable, "-m", "stress.fake_vllm"], env={**os.environ, "OUT": str(folder), "PORT": str(port())})
    try:
        ready = folder / "queue-server.ready"
        while not (ready.is_file() and ready.stat().st_size):
            if server.poll() is not None:
                raise RuntimeError("the stand-in did not start")
            await asyncio.sleep(0.1)
        lines = ready.read_text(encoding="utf-8").splitlines()
        await measure(lines[0], "stand-in", int(lines[2]), out, list(numbers or REHEARSED), scale, check_gpu=False, cases=cases)
    finally:
        server.terminate()
        server.wait()


def main(argv=None) -> int:
    parser = ArgumentParser(description=__doc__.splitlines()[0])
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--plan", action="store_true")
    action.add_argument("--rehearse", action="store_true")
    action.add_argument("--base")
    action.add_argument("--score", type=Path)
    parser.add_argument("--model", default="Qwen/Qwen3-32B-FP8")
    parser.add_argument("--pid", type=int)
    parser.add_argument("--vllm-log", type=Path, help="not used here; the runner starts every test in the same way")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--resume", action="store_true", help="go on with the episodes that a stopped start did not finish")
    args = parser.parse_args(argv)
    if args.plan:
        rows = [judge(EPISODES[number][0], predict(number)) for number in range(len(EPISODES))]
        print("| Episode | Extra requests | Rate/s | Peak of the KV cache | Breach at | First warning | Lead | False warnings |\n"
              "|---|---|---:|---:|---:|---:|---:|---:|")
        for (kind, shape, rate), row in zip(EPISODES, rows):
            def seconds(value):
                return "-" if value is None else f"{value:.0f} s"
            print(f"| {kind} | {'-' if shape is None else f'{shape[0]} in, {shape[1]} out'} | {rate or '-'} | {row['peak_kv']:.0%} | "
                  f"{seconds(row['breach_s'])} | {seconds(min(row['warnings_s'], default=None))} | {seconds(row['lead_s'])} | {row['false']} |")
        expected = score(rows)
        print("\nExpected: " + ", ".join(f"{name} {expected[name]}" for name in ("slow rise", "calm", "stall", "burst flag in a stall")))
        return 0
    if args.score:
        print(json.dumps(score_folder(args.score), indent=1))
        return 0
    if args.out is None or args.base and (args.pid is None or urlsplit(args.base).hostname not in ("127.0.0.1", "localhost")):
        parser.error("--out is needed, and with --base also --pid and an address on this machine")
    if not args.resume and any(args.out.glob("*/times.json")):
        parser.error(f"{args.out} holds episodes of an earlier start: use --resume, or a new folder")
    args.out.mkdir(parents=True, exist_ok=True)
    asyncio.run(interruptible(rehearse(args.out) if args.rehearse else measure(args.base.rstrip("/"), args.model, args.pid, args.out, order())))
    (args.out / "result.json").write_text(json.dumps({"source": "REHEARSAL, not a GPU" if args.rehearse else "vLLM", "complete": True}) + "\n",
                                          encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
