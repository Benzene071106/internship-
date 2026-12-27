"""J2: tell contention from an infrastructure stall using only client-side chunk arrival times.

Rule (frozen in docs/evidence/phase2_prereg.md): at least one request in flight and no chunk from any stream
for more than GAP_S seconds means infrastructure failure. Stalls pause only the server PID we were given.
"""
import argparse
import asyncio
import json
import os
import signal
from pathlib import Path
from time import monotonic

import aiohttp

GAP_S = 5.0
STALL_S, STALLS, SPACING_S = 20, 3, 40
STALL_CONC, CONTROL_CONC, CONTROL_S = 64, 1200, 120
PROMPT_TOKENS, MAX_TOKENS = 256, 128


STOPPED = set()


def resume(*_):
    """Never leave the server stopped: SIGTERM or an error resumes it first."""
    for pid in list(STOPPED):
        try:
            os.kill(pid, signal.SIGCONT)
        except OSError:
            pass
    STOPPED.clear()
    raise SystemExit(143)


def detect(chunk_times, window, gap_s=GAP_S):
    """Longest silence over every chunk time inside window=(start, end). Returns (flagged, longest_gap)."""
    start, end = window
    times = sorted(t for t in chunk_times if start <= t <= end)
    edges = [start, *times, end]
    longest = max(b - a for a, b in zip(edges, edges[1:]))
    return longest > gap_s, longest


async def stream(session, base, model, chunks, stop, seed):
    body = {"model": model, "prompt": [1000 + (seed * 7 + i) % 20000 for i in range(PROMPT_TOKENS)],
            "max_tokens": MAX_TOKENS, "min_tokens": MAX_TOKENS, "ignore_eos": True, "stream": True,
            "cache_salt": f"stall-{seed}-{os.getpid()}"}
    while not stop.is_set():
        try:
            async with session.post(base + "/v1/completions", json=body) as response:
                async for line in response.content:
                    if line.startswith(b"data:") and b"[DONE]" not in line:
                        chunks.append(monotonic())
        except (aiohttp.ClientError, asyncio.TimeoutError):
            await asyncio.sleep(0.5)
        body["cache_salt"] = f"stall-{seed}-{monotonic()}"


async def phase(args, concurrency, seconds, pid=None):
    chunks, stop = [], asyncio.Event()
    timeout = aiohttp.ClientTimeout(total=None, sock_read=120)
    async with aiohttp.ClientSession(timeout=timeout, connector=aiohttp.TCPConnector(limit=0)) as session:
        tasks = [asyncio.create_task(stream(session, args.base, args.model, chunks, stop, i)) for i in range(concurrency)]
        await asyncio.sleep(30)  # warmup, not measured
        begin = monotonic()
        stalls = []
        if pid:
            for n in range(STALLS):
                await asyncio.sleep(SPACING_S)
                start = monotonic()
                STOPPED.add(pid)
                os.kill(pid, signal.SIGSTOP)
                try:
                    await asyncio.sleep(STALL_S)
                finally:
                    os.kill(pid, signal.SIGCONT)
                    STOPPED.discard(pid)
                stalls.append((start, monotonic()))
            await asyncio.sleep(SPACING_S)
        else:
            await asyncio.sleep(seconds)
        end = monotonic()
        stop.set()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    return chunks, begin, end, stalls


def run(args):
    out = {"rule": {"gap_s": GAP_S}, "stall_duration_s": STALL_S}
    chunks, begin, end, stalls = asyncio.run(phase(args, STALL_CONC, 0, args.pid))
    out["stalls"] = [{"window_s": [round(a - begin, 2), round(b - begin, 2)],
                      "flagged": detect(chunks, (a, b))[0], "longest_gap_s": round(detect(chunks, (a, b))[1], 2)}
                     for a, b in stalls]
    out["chunks_stall_run"] = len(chunks)
    chunks, begin, end, _ = asyncio.run(phase(args, CONTROL_CONC, CONTROL_S))
    flagged, longest = detect(chunks, (begin, end))
    out["control"] = {"concurrency": CONTROL_CONC, "seconds": CONTROL_S, "flagged": flagged,
                      "longest_gap_s": round(longest, 2), "chunks": len(chunks)}
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--pid", type=int, required=True)
    parser.add_argument("--log")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True)
    signal.signal(signal.SIGTERM, resume)
    try:
        result = run(args)
    finally:
        resume_all = list(STOPPED)
        for pid in resume_all:
            os.kill(pid, signal.SIGCONT)
    (args.out / "stall.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
