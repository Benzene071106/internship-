"""Does the Gateway's fair queue protect a quiet team on real vLLM? Plan and pass marks: docs/fair_queue_gpu.md.

    python -m stress.fair_queue_gpu --base http://127.0.0.1:8000 --model NAME --pid PID --out DIR    # a quiet GPU, about 30 minutes
    python -m stress.fair_queue_gpu --rehearse --repeats 1 --scale 0.3 --out /tmp/fair                # a stand-in, judges nothing

It uses a vLLM that somebody else started, and stops only its own Gateways: one for each setting, all in front of that vLLM.
DIR/result.json exists only if the measurement is complete. Exit code: 0 pass, 1 fail or invalid, 2 not complete.
"""
import argparse
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import random
import signal
from statistics import median
import subprocess
import sys
from time import perf_counter, time_ns

import aiohttp
import yaml

from b200.night_queue import MODEL
from scripts.drills import until
from stress.gateway_stress import ROOT
from stress.scorecard_gpu import Program, Vllm

# The bursts of scripts/fair_queue_sim.py: (requests, requests per second, prompt tokens, output tokens).
QUIET = (40, 20, 286, 128)
BURSTS = {"none": (0, 1, 0, 0), "many chats": (600, 300, 286, 128), "long prompts": (60, 30, 3030, 32), "long answers": (700, 350, 46, 600)}
SETTINGS = {"off": None, "on": 16384, "24576": 24576}  # "on" is judged. The last one is only reported.
REPEATS, WAIT_S = 5, 300
# Pass marks, fixed before the run.
PROTECTED = 0.5    # The quiet team's TTFT p95 with the queue, as a share of the one without it, for every burst.
PRICE = 2.0        # Time until all work is done, with the queue against without it.
IDLE_COST_S = 0.05  # What the queue may add to the quiet team's TTFT p95 when nobody bursts.
HURTS = 3.0        # A burst tests something only if it makes the quiet team's TTFT p95 at least this many times worse.


def p95(values):
    ordered = sorted(values)
    return ordered[max(0, -(-95 * len(ordered) // 100) - 1)]


async def one(client, url, model, headers, prompt, output, wait=WAIT_S):
    """One streamed completion. Returns its status, or None if it was cut off or too slow, and its times in seconds."""
    start, first, status = perf_counter(), None, None
    body = {"model": model, "prompt": [random.randrange(1000, 30000) for _ in range(prompt)], "max_tokens": output,
            "min_tokens": output, "ignore_eos": True, "temperature": 0, "stream": True}
    try:
        async with client.post(url + "/v1/completions", headers=headers, json=body, timeout=aiohttp.ClientTimeout(total=wait)) as reply:
            tail = b""
            async for piece in reply.content.iter_any():  # Not line by line: hundreds of streams share this one process.
                first = first or perf_counter() - start
                tail = (tail + piece)[-64:]
            status = reply.status if reply.status != 200 or b"data: [DONE]" in tail else None
    except (aiohttp.ClientError, TimeoutError):
        pass
    return {"status": status, "ttft_s": first, "e2e_s": perf_counter() - start}


async def trial(client, url, model, burst, scale):
    """The quiet team's 2 seconds of chats, together with a burst. Returns once everything has ended."""
    async def team(name, count, rate, prompt, output):
        async def later(index):
            await asyncio.sleep(index / rate)
            return await one(client, url, model, {"X-Group": name}, prompt, max(1, round(output * scale)))
        return await asyncio.gather(*(later(index) for index in range(count)))
    start = perf_counter()
    many = burst if scale == 1 else (round(burst[0] * scale), max(1, burst[1] * scale), *burst[2:])
    quiet, bursting = await asyncio.gather(team("quiet", *QUIET), team("burst", *many))
    everything = quiet + bursting
    return {"quiet_ttft_p95_s": p95([row["ttft_s"] or WAIT_S for row in quiet]),
            "burst_ttft_p95_s": p95([row["ttft_s"] or WAIT_S for row in bursting]) if bursting else None,
            "all_done_s": perf_counter() - start, "requests": len(everything), "ok": sum(row["status"] == 200 for row in everything)}


def judge(trials):
    """Apply the pass marks to the median of the repeats. Each trial has burst, setting and the numbers of `trial`."""
    def middle(burst, setting, name):
        return median(row[name] for row in trials if (row["burst"], row["setting"]) == (burst, setting))

    def lost(setting):
        return sum(row["requests"] - row["ok"] for row in trials if row["setting"] == setting)
    if lost("off"):
        return {"verdict": "INVALID", "reasons": [f"{lost('off')} requests failed without the queue"], "checks": []}
    calm, reasons = middle("none", "off", "quiet_ttft_p95_s"), []
    added = middle("none", "on", "quiet_ttft_p95_s") - calm
    checks = [("requests lost with the queue", lost("on"), 0), ("no burst: seconds added to the quiet team's TTFT p95", added, IDLE_COST_S)]
    for burst in list(BURSTS)[1:]:
        off, on = (middle(burst, setting, "quiet_ttft_p95_s") for setting in ("off", "on"))
        if off < HURTS * calm:
            reasons.append(f"{burst}: did not hurt the quiet team, so there was nothing to protect")
        else:
            checks.append((f"{burst}: quiet team's TTFT p95, on / off", on / off, PROTECTED))
        checks.append((f"{burst}: time until all is done, on / off", middle(burst, "on", "all_done_s") / middle(burst, "off", "all_done_s"), PRICE))
    checks = [{"check": name, "value": round(value, 4), "limit": limit, "passed": value <= limit} for name, value, limit in checks]
    # One failed check decides. A burst without effect only prevents a PASS.
    return {"verdict": "FAIL" if not all(row["passed"] for row in checks) else "INVALID" if reasons else "PASS", "reasons": reasons, "checks": checks}


def raise_file_limit():
    import resource
    _, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (hard, hard))  # 740 streams need two sockets each in the Gateway.


def gateway(folder, name, base, **changes):
    """A Gateway process of our own. It keeps its configuration in its folder and its port across restarts."""
    settings = yaml.safe_load((ROOT / "configs/gateway.yaml").read_text(encoding="utf-8"))
    path = folder / f"{name}.yaml"
    program = Program(name, folder, lambda _: (sys.executable, "-m", "gateway", "--config", path), {})
    settings.update(upstream_url=base, port=program.port, log_path=str(folder / f"{name}.jsonl"),
                    slos_path=str(ROOT / "configs/slos.yaml"), **changes)
    path.write_text(yaml.safe_dump(settings), encoding="utf-8")
    return program


async def ready(client, program):
    async def answers():
        try:
            async with client.get(f"http://{program.address}/metrics") as reply:
                return reply.status == 200
        except aiohttp.ClientError:
            return False
    await until(answers)


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@asynccontextmanager
async def server(args, out, env=None):
    """Yield the address of vLLM: the given one, or a stand-in for a rehearsal."""
    if not args.rehearse:
        yield args.base.rstrip("/")
        return
    (out / "server").mkdir()
    vllm = Vllm(out / "server" / "start-01", (sys.executable, "-m", "stress.fake_vllm"), env or {})
    try:
        await vllm.start()
        yield f"http://{vllm.address}"
    finally:
        await vllm.stop()


def finish(out, result, rehearse):
    """Write the result file and return the exit code. A rehearsal can fail but never pass."""
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    if rehearse:
        result = {**result, "verdict": "NOT JUDGED", "rehearsed_verdict": result["verdict"]}
    (out / "result.json").write_text(json.dumps({"commit": commit, "rehearsal": rehearse, **result}, indent=1) + "\n", encoding="utf-8")
    for row in result["checks"]:
        print("PASS" if row["passed"] else "FAIL", json.dumps({key: value for key, value in row.items() if key != "passed"}))
    print(*result.get("reasons", ()), f"VERDICT: {result['verdict']}", sep="\n")
    return 0 if (result.get("rehearsed_verdict") or result["verdict"]) == "PASS" else 1


def new_folder(out):
    """A folder for this attempt, so that a repeated test never mixes with an interrupted one."""
    folder = out.resolve() / f"attempt-{time_ns()}"
    folder.mkdir(parents=True)
    return folder


def options(description):
    parser = argparse.ArgumentParser(description=description, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--base", help="address of the vLLM to use")
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--pid", type=int, help="process of that vLLM")
    parser.add_argument("--vllm-log", help="only noted in the result")
    parser.add_argument("--resume", action="store_true", help="accepted for the queue runner; every attempt starts from the beginning")
    parser.add_argument("--rehearse", action="store_true", help="start a stand-in for vLLM; the result judges nothing")
    return parser


async def main(args):
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    raise_file_limit()
    out = new_folder(args.out)
    gateways, trials = {}, []
    async with server(args, out, {"FAKE_READ_PER_TICK": "1000"}) as base, aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=0)) as client:
        try:
            for name, limit in SETTINGS.items():
                gateways[name] = gateway(out, f"gateway-{name}", base, auth="off", **({"fair_queue": {"max_pending_tokens": limit}} if limit else {}))
                await gateways[name].start()
                await ready(client, gateways[name])
                await asyncio.gather(*(one(client, f"http://{gateways[name].address}", args.model, {"X-Group": "warm-up"}, 286, 16) for _ in range(20)))
            with (out / "trials.jsonl").open("w", encoding="utf-8") as stream:
                for repeat in range(args.repeats):
                    for burst, shape in BURSTS.items():
                        # Each setting goes first, second and last in turn.
                        for setting in list(SETTINGS)[repeat % 3:] + list(SETTINGS)[:repeat % 3]:
                            row = {"burst": burst, "setting": setting, "repeat": repeat,
                                   **await trial(client, f"http://{gateways[setting].address}", args.model, shape, args.scale)}
                            trials.append(row)
                            stream.write(json.dumps(row) + "\n")
                            stream.flush()
                            print(json.dumps(row), flush=True)
                            if args.pid and not alive(args.pid):
                                print("vLLM has stopped, so the measurement is not complete", flush=True)
                                return 2
                            await asyncio.sleep(2)
        finally:
            for program in gateways.values():
                await program.stop()
    return finish(args.out, {**judge(trials), "vllm_log": args.vllm_log, "trials": trials}, args.rehearse)


if __name__ == "__main__":
    parser = options(__doc__)
    parser.add_argument("--repeats", type=int, default=REPEATS)
    parser.add_argument("--scale", type=float, default=1.0, help="with --rehearse: a smaller burst and shorter answers")
    chosen = parser.parse_args()
    if chosen.rehearse == bool(chosen.base):
        parser.error("give --base or --rehearse")
    if not chosen.rehearse and (chosen.scale != 1 or chosen.repeats != REPEATS):
        parser.error("--scale and --repeats are for rehearsals; the plan is fixed")
    os.chdir(ROOT)
    sys.exit(asyncio.run(main(chosen)))
