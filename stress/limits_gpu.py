"""What does an in-flight limit for one team do on real vLLM? Plan and pass marks: docs/evidence/policy_limits_prereg.md.

    python -m stress.limits_gpu --base http://127.0.0.1:8000 --model NAME --pid PID --out DIR    # a quiet GPU, about 30 minutes
    python -m stress.limits_gpu --rehearse --repeats 1 --scale 0.2 --out /tmp/limits              # a stand-in, judges nothing

It only measures. scripts/policy_limits_check.py compares the result with predictions that were published before the run.
It uses a vLLM that somebody else started, and stops only its own Gateways. Exit code: 0 measured, 1 invalid, 2 not complete.
"""
import asyncio
import json
import os
import signal
import sys
from time import perf_counter

import aiohttp

from stress.fair_queue_gpu import ROOT, WAIT_S, alive, finish, gateway, new_folder, one, options, p95, raise_file_limit, ready, server

# (requests per second, prompt tokens, output tokens), all for SECONDS. A burst of 2 s would only fill the limit once.
SECONDS = 20
QUIET = (5, 286, 128)
HEAVY = {"many chats": (100, 286, 128), "long prompts": (10, 3030, 64), "long answers": (40, 46, 600)}
QUEUE = {"max_pending_tokens": 16384}
SETTINGS = {"none": {}, "16": {"group_limits": {"heavy": 16}}, "64": {"group_limits": {"heavy": 64}},
            "128": {"group_limits": {"heavy": 128}}, "64 and queue": {"group_limits": {"heavy": 64}, "fair_queue": QUEUE}}
REPEATS = 3


async def trial(client, url, model, heavy, scale):
    """The quiet team and the heavy team side by side. Returns once everything has ended."""
    async def team(name, rate, prompt, output):
        async def later(index):
            await asyncio.sleep(index / rate)
            return await one(client, url, model, {"X-Group": name}, prompt, max(1, round(output * scale)))
        return await asyncio.gather(*(later(index) for index in range(int(SECONDS * scale * rate))))
    start = perf_counter()
    quiet, busy = await asyncio.gather(team("quiet", *QUIET), team("heavy", *heavy))
    served = [row for row in busy if row["status"] == 200]
    return {"quiet_ttft_p95_s": p95([row["ttft_s"] or WAIT_S for row in quiet]),
            "burst_ttft_p95_s": p95([row["ttft_s"] for row in served]) if served else None,
            "served": len(served) / len(busy), "all_done_s": perf_counter() - start, "requests": len(quiet) + len(busy),
            "failed": sum(row["status"] != 200 for row in quiet) + sum(row["status"] not in (200, 429) for row in busy)}


async def main(args):
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    raise_file_limit()
    out = new_folder(args.out)
    gateways, trials, names = {}, [], list(SETTINGS)
    async with server(args, out, {"FAKE_READ_PER_TICK": "1000"}) as base, aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=0)) as client:
        try:
            for name, changes in SETTINGS.items():
                gateways[name] = gateway(out, f"gateway-{name.replace(' ', '-')}", base, auth="off", **changes)
                await gateways[name].start()
                await ready(client, gateways[name])
                await asyncio.gather(*(one(client, f"http://{gateways[name].address}", args.model, {"X-Group": "warm-up"}, 286, 16) for _ in range(20)))
            with (out / "trials.jsonl").open("w", encoding="utf-8") as stream:
                for repeat in range(args.repeats):
                    for burst, shape in HEAVY.items():
                        for name in names[repeat:] + names[:repeat]:  # Each repeat begins with another setting.
                            row = {"burst": burst, "setting": name, "repeat": repeat,
                                   **await trial(client, f"http://{gateways[name].address}", args.model, shape, args.scale)}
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
    failed = sum(row["failed"] for row in trials)
    finish(args.out, {"verdict": "INVALID" if failed else "MEASURED", "reasons": [f"{failed} requests failed"] if failed else [], "checks": [],
                      "vllm_log": args.vllm_log, "trials": trials}, args.rehearse)
    return 1 if failed else 0


if __name__ == "__main__":
    parser = options(__doc__)
    parser.add_argument("--repeats", type=int, default=REPEATS)
    parser.add_argument("--scale", type=float, default=1.0, help="with --rehearse: less time and shorter answers")
    chosen = parser.parse_args()
    if chosen.rehearse == bool(chosen.base):
        parser.error("give --base or --rehearse")
    if not chosen.rehearse and (chosen.scale != 1 or chosen.repeats != REPEATS):
        parser.error("--scale and --repeats are for rehearsals; the plan is fixed")
    os.chdir(ROOT)
    sys.exit(asyncio.run(main(chosen)))
