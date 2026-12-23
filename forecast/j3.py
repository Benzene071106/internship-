"""J3: test F4 v3 on latencies measured on the DGX. Plan and pass marks: docs/f4_j3_plan.md.

  python -m forecast.j3 plan                         # CPU: cut the episodes out of BurstGPT (already done, in docs/)
  python -m forecast.j3 collect --gpu-index 0 --out ~/sweeps/j3-<commit> --allocation <id>    # DGX, about 2.5 h
  python -m forecast.j3 score ~/sweeps/j3-<commit>   # once
"""
from __future__ import annotations

from argparse import ArgumentParser
import asyncio
import gzip
import json
import math
import os
from pathlib import Path
import random
import signal
import subprocess
import sys
import time

import numpy as np

from forecast import core, evaluate, simulated
from scripts.gpu_alone import require_alone

EPISODES = evaluate.ROOT / "docs/f4_j3_episodes.json.gz"
BEFORE_S, AFTER_S = 240.0, 90.0   # an episode is four minutes before the moment and a minute and a half after
BREACHES, NEAR_MISSES = 15, 9
MIN_CACHE_BREACHES = 5
SEED = 71


def find_episodes(requests) -> list[tuple[str, float]]:
    """(kind, start) of the moments worth replaying, according to the simulated server.

    A breach has a full cache. A near miss is a peak of 50% to 90% of the cache with no breach within ten minutes.
    """
    world = simulated.run(requests)
    slow, kv, t = world.breach(evaluate.TARGET_S), world.series.kv, world.series.t
    starts = core.onsets(slow)
    found = [("breach", t[onset]) for onset, full in zip(starts, evaluate.cache_full(world.series, slow)) if full]
    around = round(600 / core.TICK_S)
    left = np.where(slow, 0, kv)
    while (peak := int(left.argmax())) >= 0 and left[peak] >= 0.5:
        near = slice(max(0, peak - around), peak + around)
        if kv[peak] < 0.9 and not slow[near].any():
            found.append(("near miss", t[peak]))
        left[near] = 0
    return [(kind, float(at) - BEFORE_S) for kind, at in sorted(found, key=lambda one: one[1]) if at > BEFORE_S]


def plan(rows, seed: int = SEED) -> list[dict]:
    """The same episodes every time: chosen from all FIT days at the speed of the simulation, then checked one by one."""
    requests = simulated.traffic(rows, (0, 47), evaluate.SPEED, seed)
    found, rng = find_episodes(requests), random.Random(seed)
    arrival = np.array([request[0] for request in requests])
    chosen, taken = [], []
    for kind, wanted in (("breach", BREACHES), ("near miss", NEAR_MISSES)):
        pool = [start for one, start in found if one == kind]
        rng.shuffle(pool)
        for start in pool:
            if wanted and all(abs(start - other) >= BEFORE_S + AFTER_S for other in taken):
                low, high = np.searchsorted(arrival, [start, start + BEFORE_S + AFTER_S])
                part = [(at - start, prompt, output, "") for at, prompt, output, _ in requests[low:high]]
                world = simulated.run(part)
                if bool(world.breach(evaluate.TARGET_S).any()) != (kind == "breach"):
                    continue  # it needed the traffic before the episode
                taken.append(start)
                wanted -= 1
                chosen.append({"kind": kind, "seconds": BEFORE_S + AFTER_S,
                               "requests": [[round(at, 3), prompt, output] for at, prompt, output, _ in part]})
    rng.shuffle(chosen)
    return [{"id": number, **episode} for number, episode in enumerate(chosen)]


async def replay(base: str, model: str, episodes: list[dict], out: Path, tick_s: float = core.TICK_S) -> None:
    """Send every request at its time, whatever the server does, and read the gauges every tick."""
    import aiohttp
    from b200.loadtest import GAUGE, fetch_metrics, read_completion_stream, scalar

    async def send(session, episode, number, planned, prompt, output, start, file):
        await asyncio.sleep(max(0, start + planned - time.perf_counter()))
        words = random.Random(SEED * 1_000_003 + episode * 100_003 + number)
        body = {"model": model, "prompt": [words.randint(1000, 30000) for _ in range(prompt)], "max_tokens": output,
                "min_tokens": output, "ignore_eos": True, "temperature": 0.0, "stream": True,
                "stream_options": {"include_usage": True}, "cache_salt": f"j3-{os.getpid()}-{episode}-{number}"}
        sent, ttft = time.perf_counter(), None
        try:
            async with session.post(base + "/v1/completions", json=body) as response:
                response.raise_for_status()
                _, ttft, _, _ = await read_completion_stream(response.content, sent)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as error:
            failed = type(error).__name__
        else:
            failed = None
        file.write(json.dumps({"episode": episode, "planned_s": planned, "sent_s": sent - start, "ttft_s": ttft,
                               "prompt": prompt, "output": output, "error": failed}) + "\n")

    async def watch(session, episode, start, seconds, file):
        for tick in range(1, int(seconds / tick_s) + 1):
            await asyncio.sleep(max(0, start + tick * tick_s - time.perf_counter()))
            metrics = await fetch_metrics(session, base) or {}
            values = {name: scalar(metrics, GAUGE[name]) for name in ("kv", "running", "waiting")}
            file.write(json.dumps({"episode": episode, "t": time.perf_counter() - start,
                                   **{name: value if math.isfinite(value) else None for name, value in values.items()}}) + "\n")
            file.flush()

    async def idle(session):
        for _ in range(600):
            metrics = await fetch_metrics(session, base)
            if metrics and all(scalar(metrics, GAUGE[name]) == 0 for name in ("running", "waiting")):
                return
            await asyncio.sleep(1)
        raise RuntimeError("the server did not become idle within ten minutes")

    limits = {"timeout": aiohttp.ClientTimeout(total=900), "connector": aiohttp.TCPConnector(limit=0)}
    with (out / "requests.jsonl").open("x", encoding="utf-8") as sent, (out / "scrapes.jsonl").open("x", encoding="utf-8") as seen:
        async with aiohttp.ClientSession(**limits) as session:
            for episode in episodes:
                await idle(session)
                start = time.perf_counter() + 0.05
                await asyncio.gather(watch(session, episode["id"], start, episode["seconds"], seen),
                                     *(send(session, episode["id"], number, *request, start, sent)
                                       for number, request in enumerate(episode["requests"])))
                sent.flush()
    (out / "replay.json").write_text(json.dumps({"episodes": len(episodes)}) + "\n", encoding="utf-8")


def load(out: Path) -> list[simulated.World]:
    def rows(name):
        grouped: dict[int, list] = {}
        for line in (out / name).read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            grouped.setdefault(row["episode"], []).append(row)
        return grouped

    requests, scrapes, worlds = rows("requests.jsonl"), rows("scrapes.jsonl"), []
    for episode in sorted(requests):
        def column(source, name):
            return np.array([np.nan if row[name] is None else row[name] for row in source[episode]], float)
        arrival, ttft, t = column(requests, "sent_s"), column(requests, "ttft_s"), column(scrapes, "t")
        answered = np.isfinite(ttft)
        series = core.Series(t, column(scrapes, "kv"), column(scrapes, "running"), column(scrapes, "waiting"),
                             np.searchsorted(np.sort(arrival), t, "right").astype(float),
                             simulated.rolling_p95(t, (arrival + ttft)[answered], ttft[answered]))
        worlds.append(simulated.World(series, arrival, ttft))
    return worlds


def verdict(table: dict[str, dict], auc: float) -> str:
    mine = table["F4 v3"]
    if mine["cache_onsets"] < MIN_CACHE_BREACHES:
        return "NO VERDICT"
    passed = (mine["cache_warned"] >= 0.65 * mine["cache_onsets"] and mine["precision"] >= 0.50
              and (mine["median_lead_s"] or 0) >= evaluate.USEFUL_S and auc >= 0.80
              and all(mine["useful_f1"] > row["useful_f1"] for name, row in table.items() if name != "F4 v3"))
    return "PASS" if passed else "FAIL"


def score(out: Path, planned: list[dict]) -> dict:
    manifest = json.loads((out / "f1_grid_manifest.json").read_text(encoding="utf-8"))
    if manifest["status"] != "COMPLETE" or manifest.get("replay", {}).get("status") != "complete":
        raise ValueError("the run is not COMPLETE: nothing is scored")
    require_alone(out)
    errors = [json.loads(line)["error"] for line in (out / "requests.jsonl").read_text(encoding="utf-8").splitlines()]
    if (failed := sum(error is not None for error in errors)) > 0.01 * len(errors):
        raise ValueError(f"{failed} of {len(errors)} requests failed: the run is not valid")
    worlds = load(out)
    if [len(world.arrival) for world in worlds] != [len(episode["requests"]) for episode in planned]:
        raise ValueError("the requests are not those of the plan")
    level = json.loads((evaluate.ROOT / "docs/f4_v3_fit.json").read_text(encoding="utf-8"))["kv_level"]
    risk, event = [], []
    for world in worlds:  # the episodes are short, so ROC-AUC is taken over all of them together
        calm, soon = core.labels(world.breach(evaluate.TARGET_S), evaluate.HORIZON_S)
        risk.append(core.projected_kv(world.series)[calm])
        event.append(soon[calm])
    auc, table = core.roc_auc(np.concatenate(risk), np.concatenate(event)), evaluate.compare(level, worlds)
    return {"verdict": verdict(table, auc), "auc_pooled": auc, "commit": manifest["settings"]["commit"], "table": table}


def read_plan() -> list[dict]:
    with gzip.open(EPISODES, "rt", encoding="utf-8") as file:
        return json.load(file)


def collect(args) -> None:
    """Start the reviewed vLLM server on an idle GPU, replay, and stop it. Same gates as the F1 sweeps."""
    from b200 import f1_clean_sweep as sweep
    if os.environ.get("FORCE") == "1" or os.environ.get("DRY_RUN") == "1":
        raise ValueError("this run needs ordinary launch settings")
    signal.signal(signal.SIGTERM, sweep._interrupt)  # vLLM has its own session, so only this process can stop it.
    commit, _ = sweep.git_preflight(False)
    gpu_uuid, _, _ = sweep.gpu_plane(args.gpu_index)
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    manifest = sweep.GridManifest(out, {
        "tier": "J3", "commit": commit, "gpu_uuid": gpu_uuid, "gpu_index": args.gpu_index, "allocation": args.allocation,
        "max_num_seqs": args.max_seqs, "batch_tokens": sweep.BATCH_TOKENS, "model": sweep.MODEL, "port": args.port})
    manager = sweep.CleanServer(manifest, args.port, sweep.BATCH_TOKENS)
    try:
        sweep.require_idle(manifest)
        server = manager.start()
        manifest.current = "replay"  # marks the GPU samples that count
        sweep.script_phase(manifest, manager, server, "replay", [
            sys.executable, "-m", "forecast.j3", "replay", "--base", server["base"], "--model", sweep.MODEL,
            "--out", str(out)], 5 * 3600, "replay.json")
        if manifest.data["replay"]["status"] != "complete":
            raise RuntimeError("the replay failed: see replay.log")
        manifest.data["status"] = "COMPLETE"
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyboardInterrupt) as error:
        manifest.data["reason"] = str(error) or "interrupted"
        raise
    finally:
        if manager.attempts:
            manager.stop(manager.attempts[-1])
        manifest.save()


def main(argv=None):
    parser = ArgumentParser(description=__doc__.splitlines()[0])
    steps = parser.add_subparsers(dest="step", required=True)
    steps.add_parser("plan").add_argument("--data", type=Path, default=evaluate.ROOT / "data/BurstGPT_1.csv")
    run = steps.add_parser("collect")
    run.add_argument("--gpu-index", type=int, required=True)
    run.add_argument("--allocation", required=True)
    run.add_argument("--port", type=int, default=8000)
    run.add_argument("--max-seqs", type=int, default=2048)
    run.add_argument("--out", type=Path, required=True)
    send = steps.add_parser("replay", help="only the traffic, against a server that is already running")
    send.add_argument("--base", required=True)
    send.add_argument("--model", required=True)
    send.add_argument("--out", type=Path, required=True)
    result = steps.add_parser("score")
    result.add_argument("out", type=Path)
    result.add_argument("--json-out", type=Path)
    args = parser.parse_args(argv)
    if args.step == "plan":
        from twinpipe.burstgpt import load as load_trace
        episodes = plan(load_trace(args.data, evaluate.ROOT / "configs/burstgpt_split.yaml").rows)
        EPISODES.write_bytes(gzip.compress(json.dumps(episodes, separators=(",", ":")).encode(), mtime=0))
        for episode in episodes:
            print(episode["id"], episode["kind"], len(episode["requests"]), "requests")
    elif args.step == "collect":
        collect(args)
    elif args.step == "replay":
        args.out.mkdir(parents=True, exist_ok=True)
        asyncio.run(replay(args.base, args.model, read_plan(), args.out))
    else:
        found = score(args.out, read_plan())
        if args.json_out:
            args.json_out.write_text(json.dumps(found, indent=1) + "\n", encoding="utf-8")
        print(found["verdict"], json.dumps({name: {key: row[key] for key in (
            "cache_warned", "cache_onsets", "warned", "onsets", "false_alarms", "precision", "median_lead_s", "useful_f1")}
            for name, row in found["table"].items()}, indent=1), f"ROC-AUC {found['auc_pooled']:.3f}")


if __name__ == "__main__":
    main()
