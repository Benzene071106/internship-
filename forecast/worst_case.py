"""F4's part of the worst-case test: read one folder and say how the two early warnings did. Pass marks: docs/f4_worst_case.md.

  python -m forecast.worst_case --watch http://127.0.0.1:8000 DIR     # next to the test: writes DIR/kv.jsonl until it is stopped
  python -m forecast.worst_case DIR                                   # afterwards, once

DIR needs three files. All times are Unix seconds.
  events.json     [{"kind": "calm" | "slow rise" | "flood" | "stall", "start": 0, "end": 0}, ...]; other kinds are ignored
  gateway.jsonl   the Gateway's request log, written with `late_warning: {}` and without `fair_queue`
  kv.jsonl        {"t": 0, "kv": 0.0 or null} every five seconds
"""
from __future__ import annotations

from argparse import ArgumentParser
import asyncio
import json
import math
from pathlib import Path
import time

import numpy as np

from forecast import burst, core
from forecast.burst_log import outcomes
from forecast.trouble import TARGET_S, USEFUL_S, warning_starts

MIN_SLOW, WRONG_WHEN_CALM = 100, 0.01


def judge(events: list[dict], rows: list[dict], kv: list[dict], rule=core.Watcher) -> dict:
    if any(row.get("expected_wait_s") is None for row in rows):
        raise ValueError("the Gateway ran without late_warning: nothing is scored")
    if any(row.get("refused_late") for row in rows):
        raise ValueError("the Gateway refused requests: nothing is scored")
    starts = warning_starts(((row["t"], row["kv"]) for row in kv), rule)
    seen = {kind: [] for kind in ("calm", "slow rise", "flood", "stall")}
    for event in events:
        if event["kind"] not in seen:
            continue
        low, high = event["start"], event["end"]
        if (read := sum(low <= row["t"] <= high for row in kv)) < 0.8 * (high - low) / core.TICK_S:
            raise ValueError(f"the cache was read only {read} times during {event['kind']}: nothing is scored")
        arrival, ttft, wait, _ = outcomes([row for row in rows if low <= row["ts_start"] < high], TARGET_S)
        late, flag = ~(ttft <= TARGET_S), wait > TARGET_S
        at = np.arange(low, high, core.TICK_S)
        slow = at[core.onsets(core.breach(at, arrival, ttft, TARGET_S))]
        warned = [start for start in starts if low <= start <= high]
        entry = {"start": low, "requests": len(arrival), "late": int(late.sum()), "flagged": int(flag.sum()),
                 "right": int((flag & late).sum()), "warnings": len(warned)}
        if event["kind"] == "slow rise":
            before = [float(slow[0]) - start for start in warned if start < slow[0]] if len(slow) else []
            entry.update(breach=len(slow) > 0, lead_s=max(before, default=None))
        if event["kind"] == "flood":
            entry.update(first_wave=burst.score((arrival, ttft, None), flag, TARGET_S))
        seen[event["kind"]].append(entry)

    def verdict(known, passed):
        return "NO VERDICT" if not known else "PASS" if passed else "FAIL"
    calm, stalls = seen["calm"], seen["stall"]
    rises = [entry for entry in seen["slow rise"] if entry["breach"]]
    wave = burst.total([entry["first_wave"] for entry in seen["flood"]]) if seen["flood"] else {"slow": 0}
    in_time = sum(entry["requests"] - entry["late"] for entry in calm)
    wrong_calm, wrong_stall = (sum(entry["flagged"] - entry["right"] for entry in part) for part in (calm, stalls))
    flagged = sum(entry["flagged"] for entry in stalls)
    healthy = bool(in_time) and all(entry["late"] <= 0.05 * entry["requests"] for entry in calm)
    return {
        "v3 warns before a slow rise breaks the target": verdict(rises, all((e["lead_s"] or 0) >= USEFUL_S for e in rises)),
        "v3 stays quiet when calm": verdict(healthy, not any(entry["warnings"] for entry in calm)),
        "v4 flags a flood": verdict(wave["slow"] >= MIN_SLOW, (wave.get("right") or 0) >= burst.RIGHT
                                    and (wave.get("found") or 0) >= burst.FOUND),
        "v4 is right during a stall": verdict(flagged, wrong_stall <= (1 - burst.RIGHT) * flagged),
        "v4 stays quiet when calm, also after a crash": verdict(healthy, wrong_calm <= WRONG_WHEN_CALM * in_time),
        "first_wave": wave, "events": seen}


async def watch(base: str, file, tick_s: float = core.TICK_S) -> None:
    import aiohttp
    from b200.loadtest import GAUGE, fetch_metrics, scalar
    async with aiohttp.ClientSession() as session:
        due = time.monotonic()
        while True:
            value = scalar(await fetch_metrics(session, base) or {}, GAUGE["kv"])
            file.write(json.dumps({"t": time.time(), "kv": value if math.isfinite(value) else None}) + "\n")
            file.flush()
            due = max(due + tick_s, time.monotonic())
            await asyncio.sleep(due - time.monotonic())


def lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def main(argv=None) -> int:
    parser = ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--watch", metavar="URL", help="the address of vLLM, not of the Gateway")
    args = parser.parse_args(argv)
    if args.watch:
        with (args.folder / "kv.jsonl").open("a", encoding="utf-8") as file:
            asyncio.run(watch(args.watch.rstrip("/"), file))
    events = json.loads((args.folder / "events.json").read_text(encoding="utf-8"))
    print(json.dumps(judge(events, lines(args.folder / "gateway.jsonl"), lines(args.folder / "kv.jsonl")), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
