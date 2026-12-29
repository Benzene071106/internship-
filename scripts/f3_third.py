"""The third F3 test: long incidents for F3 v6, most of them with clients that read before they ask again.

Plan and pass marks: docs/evidence/f3_third_prereg.md. It goes through the Gateway, and F3 reads the Gateway's own log.

    python scripts/f3_third.py --plan               # the cases
    python scripts/f3_third.py --rehearse           # the scoring on 20 simulated servers. MODELED, never a DGX result
    python scripts/f3_third.py --base URL --model NAME --pid PID --vllm-log FILE --out DIR    # measure; --resume to continue
    python scripts/f3_third.py --score DIR          # once
"""
import argparse
import asyncio
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, replace
from functools import partial
import json
import os
from pathlib import Path
from random import Random
import signal
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from b200.loadtest import parse_kv_cache_tokens  # noqa: E402
from enginesim import Request, quantile, simulate  # noqa: E402
from scripts import f3_second  # noqa: E402
from scripts.f3_cases import PREFIX_TOKENS, SERVER, TARGET_S, VICTIM, Case, rival, subsets, truth  # noqa: E402
from twinloop import f3_clients, f3_incident, f3_loop  # noqa: E402

LENGTH_S, WINDOW_S = 120.0, 45.0      # nobody asks after LENGTH_S; the second question to F3 is about the last WINDOW_S
STOP_AT_S, STOP_S = 90.0, 15.0        # `stopped` cases: the server does nothing for a while
MIN_CLEAR, MIN_HARMLESS, MIN_RIGHT = 12, 12, 0.90
SIMPLE = {"most_requests": lambda r: 1, "most_tokens": lambda r: r.prompt + r.output}


@dataclass(frozen=True)
class Team:
    """Requests at random times (`rate`) until `stop`, or `clients` that start over `ramp` seconds and pause about `pause` seconds after each answer."""
    prompt: int
    output: int
    rate: float = 0.0
    stop: float = LENGTH_S
    clients: int = 0
    ramp: float = 0.0
    pause: float = 0.0


def fits(prompt, output):
    """How many such requests the server holds at once."""
    return min(SERVER.max_num_seqs, SERVER.kv_tokens // (prompt + output))


def quiet(r):
    return Team(r.randint(100, 500), r.randint(32, 160), rate=r.uniform(1.5, 3))


def readers(r):
    """A few clients that pause: innocent."""
    return Team(r.randint(200, 800), r.randint(64, 200), clients=r.randint(8, 25), ramp=r.uniform(0, 20), pause=r.uniform(3, 10))


def chatter(r):
    """Many tiny requests: innocent, but it sends the most."""
    return Team(48, 8, rate=r.uniform(15, 30))


def stream(r, share, stop=LENGTH_S):
    """`share`: of what the server can do, roughly."""
    prompt, output = r.randint(400, 2000), r.randint(80, 250)
    return Team(prompt, output, rate=share * 10_000 / (prompt + 1.25 * output), stop=stop)


def crowd(r, share, pause):
    """`share`: of the places on the server that these clients would fill if none of them had to wait."""
    prompt, output = r.randint(100, 600), r.randint(50, 160)
    return Team(prompt, output, clients=int(fits(prompt, output) * share * (1 + pause / 15)), ramp=r.uniform(5, 25), pause=pause)


def cases():
    """The numbers are the first draw of this seed; nothing was drawn again."""
    r, out = Random(261226), []

    def add(kind, victim, *others):
        names = ["CSE", "OPS"]
        r.shuffle(names)
        out.append(Case(f"{kind} {sum(c.name.startswith(kind + ' ') for c in out)}", {VICTIM: victim, **dict(zip(names, others))}, kind == "stopped"))
    for i in range(8):  # a crowd that is too large, next to a team that is busy too
        second = stream(r, r.uniform(0.3, 0.6)) if i % 2 else crowd(r, r.uniform(0.4, 0.8), r.uniform(3, 10))
        add("two busy", quiet(r), crowd(r, r.uniform(0.9, 1.2), r.uniform(3, 10)), second)
    for i in range(4):
        add("pausing", quiet(r), crowd(r, r.uniform(1.0, 1.3), r.uniform(3, 10)), (readers, chatter)[i % 2](r))
    for i in range(1):
        add("waiting", quiet(r), crowd(r, r.uniform(1.0, 1.3), 0.0), (readers, chatter)[i % 2](r))
    for i in range(2):  # the flood is over before the last 45 s, its queue is not
        add("gone", quiet(r), stream(r, r.uniform(1.6, 2.0), r.uniform(50, 60)), (readers, chatter)[i % 2](r))
    for i in range(2):
        add("self", crowd(r, r.uniform(1.0, 1.3), r.uniform(3, 10)), (readers, chatter)[i % 2](r))
    for i in range(4):
        add("calm", quiet(r), readers(r), (readers, chatter)[i % 2](r))
    for i in range(4):
        add("stopped", quiet(r), readers(r), (readers, chatter)[i % 2](r))
    return out


def needed(case):
    return [tuple(case.loads)] if case.name.startswith("calm") else subsets(case)


def trials():
    """Every measurement, shuffled, so that a slow drift of the server does not line up with one case."""
    plan = [(case, subset, 0) for case in cases() for subset in needed(case)]
    Random(261227).shuffle(plan)
    return plan


class Sender:
    """What one team does in one case. Each client has its own dice, so it behaves the same with and without the others."""

    def __init__(self, case, name):
        self.team, self.name = case.loads[name], f"{case.name} {name}"
        self.dice = [Random(f"{self.name} {i}") for i in range(self.team.clients)]

    def size(self, r):
        return max(PREFIX_TOKENS + 1, int(self.team.prompt * r.uniform(0.6, 1.4))), max(1, int(self.team.output * r.uniform(0.6, 1.4)))

    def first(self):
        """(time, prompt, output, client) of all that does not wait for an answer. A steady stream has client None."""
        if self.team.clients:
            return [(i * self.team.ramp / self.team.clients, *self.size(r), i) for i, r in enumerate(self.dice)]
        r, at, out = Random(self.name), 0.0, []
        while (at := at + r.expovariate(self.team.rate)) < self.team.stop:
            out.append((at, *self.size(r), None))
        return out

    def next(self, client, finished):
        """The client's next request after an answer at `finished`, or None."""
        if client is None:
            return None
        r = self.dice[client]
        at = finished + (r.expovariate(1 / self.team.pause) if self.team.pause else r.uniform(0.001, 0.02))
        return (at, *self.size(r), client) if at < LENGTH_S else None


async def measure(case, subset, base, model, pid):
    """One trial through a fresh Gateway. Returns when the victim asked and how long it waited, and the Gateway's log."""
    import aiohttp
    from gateway.app import create_app, load_config
    from stress.mock_vllm import serve

    # The Gateway opens a new connection to vLLM for every request. After a freeze vLLM closes the idle ones, with the requests that wait in them.
    clients, fresh = aiohttp.TCPConnector(limit=0), partial(aiohttp.TCPConnector, force_close=True)
    with TemporaryDirectory() as folder, patch.object(aiohttp, "TCPConnector", fresh):
        log = Path(folder) / "gateway.jsonl"
        config = replace(load_config(ROOT / "configs/gateway.yaml"), upstream_url=base, log_path=log, group_limits={})
        async with serve(create_app(config)) as gateway, aiohttp.ClientSession(connector=clients) as http:
            start, done = perf_counter() + 0.1, []

            async def ask(tenant, sender, request):
                while request:
                    at, prompt, output, client = request
                    body = {"model": model, "prompt": f"request {uuid4().hex} " + " ".join(["fixture"] * (prompt - PREFIX_TOKENS)),
                            "stream": True, "max_tokens": output, "ignore_eos": True}
                    await asyncio.sleep(max(0, start + at - perf_counter()))
                    sent, first, finished = perf_counter(), None, False
                    try:
                        async with http.post(gateway + "/v1/completions", headers={"X-Group": tenant}, json=body) as response:
                            async for line in response.content:
                                if first is None and line.startswith(b"data:") and b"[DONE]" not in line:
                                    first = perf_counter() - sent
                                finished = finished or line.strip() == b"data: [DONE]"
                    except aiohttp.ClientError:
                        pass
                    done.append((tenant, sent - start, first if finished else None))
                    request = sender.next(client, perf_counter() - start) if finished else None

            async def stop():
                await asyncio.sleep(0.1 + STOP_AT_S)
                try:
                    os.kill(pid, signal.SIGSTOP)
                    await asyncio.sleep(STOP_S)
                finally:
                    os.kill(pid, signal.SIGCONT)

            stopped = asyncio.create_task(stop()) if case.pause and pid else None
            senders = {t: Sender(case, t) for t in subset}
            await asyncio.gather(*(ask(t, s, request) for t, s in senders.items() for request in s.first()))
            if stopped:
                await stopped
        rows = f3_loop.read_log(log)
    failed = sum(ttft is None for *_, ttft in done) + abs(len(rows) - len(done))
    return {"failed": failed, "ttft": [(at, ttft) for tenant, at, ttft in done if tenant == VICTIM], "log": [asdict(r) for r in rows]}


def judge(measured):
    """`measured`: {case name: ({frozenset: [(sent, ttft)] of the victim}, log of the run with everybody, engine)}."""
    rows = []
    for case in cases():
        seen, log, engine = measured[case.name]
        targets, begin = dict.fromkeys(case.loads, TARGET_S), min(r.arrival for r in log)
        for view, since in (("whole", 0.0), ("last 45 s", LENGTH_S - WINDOW_S)):
            p95 = {s: quantile([ttft for at, ttft in values if at >= since], 0.95) for s, values in seen.items()}
            if case.name.startswith("calm"):
                expected, parts = ("OK" if p95[frozenset(case.loads)] <= TARGET_S else "INVALID"), None
            else:
                expected, parts = truth(case, p95)
            start = begin + since
            row = {"case": case.name, "view": view, "truth": expected, "p95_s": round(p95[frozenset(case.loads)], 2)}
            if parts:
                row["parts_s"] = {t: round(s, 2) for t, s in parts.items()}
            judged = [r for r in log if r.arrival >= start]
            found = f3_clients.explain(log, targets, engine, start)
            row |= {"v4": f3_incident.explain(judged, targets, engine)["victims"][VICTIM]["answer"],
                    "v5": f3_loop.explain(log, targets, engine, start)["victims"][VICTIM]["answer"],
                    "v6": found["victims"][VICTIM]["answer"], "clients": found["clients"], "factor": found["server_time_factor"],
                    **{name: rival(judged, weight) for name, weight in SIMPLE.items()}}
            rows.append(row)
    return verdict(rows)


def verdict(rows):
    who, views = ("v4", "v5", "v6", *SIMPLE), {}
    blamed = [r for r in rows if r["truth"] in ("SELF", "CSE", "OPS")]
    for view in ("whole", "last 45 s"):
        some = [r for r in blamed if r["view"] == view]
        views[view] = {"scored": len(some), "right": {w: sum(r[w] == r["truth"] for r in some) for w in who}}
    others = [r for r in rows if r["truth"] in ("OK", "NON_LOAD")]
    harmless = {"scored": len(others), "right": {w: sum(r[w] == r["truth"] for r in others) for w in who}}
    wrong = [f"{r['case']}, {r['view']}: {r['v6']} instead of {r['truth']}" for r in blamed + others if r["v6"] in ("SELF", "CSE", "OPS") and r["v6"] != r["truth"]]
    total = {w: sum(v["right"][w] for v in views.values()) for w in who}
    good = (all(v["right"]["v6"] >= MIN_RIGHT * v["scored"] for v in views.values()) and harmless["right"]["v6"] >= MIN_RIGHT * harmless["scored"]
            and total["v6"] > max(total[w] for w in SIMPLE) and len(wrong) <= 1)
    enough = all(v["scored"] >= MIN_CLEAR for v in views.values()) and harmless["scored"] >= MIN_HARMLESS
    return {"verdict": "INCONCLUSIVE" if not enough else "PASS" if good else "FAIL", "clear_cause": views, "nobody_to_blame": harmless,
            "wrong_name_by_v6": wrong, "cases": rows}


def load(path):
    done = f3_second.saved(path)
    if bad := [name for name, row in done.items() if row["failed"]]:
        raise SystemExit(f"INVALID: requests failed in {bad}; nothing is scored")
    if missing := [t for t in trials() if f3_second.key(*t) not in done]:
        raise SystemExit(f"{len(missing)} trials are missing; nothing is scored")
    out = {}
    for case in cases():
        row = done[f3_second.key(case, tuple(case.loads), 0)]
        out[case.name] = ({frozenset(s): done[f3_second.key(case, s, 0)]["ttft"] for s in needed(case)},
                          [f3_loop.Timed(**r) for r in row["log"]], replace(SERVER, kv_tokens=row["kv_tokens"]))
    return out


def play(case, subset, engine, noise):
    """The same trial on a simulated server. Returns the finished requests."""
    senders, client_of, requests = {t: Sender(case, t) for t in subset}, {}, []

    def ask(tenant, request):
        at, prompt, output, client = request
        made = Request(at + noise.uniform(0, 0.004), prompt - noise.randint(0, 6), output, tenant)
        client_of[id(made)] = made, client  # keeps it alive, so that its id stays its own
        return made
    for tenant, sender in senders.items():
        requests += [ask(tenant, request) for request in sender.first()]

    def following(result):
        tenant = result.request.tenant
        request = senders[tenant].next(client_of[id(result.request)][1], result.finish)
        return ask(tenant, request) if request else None
    return simulate(requests, engine, on_finish=following)


def simulated(seed, spread):
    """The same measurements on a server whose speed differs from F3's in every constant by up to `spread`."""
    r = Random(seed)
    engine = replace(SERVER, **{n: getattr(SERVER, n) * r.uniform(1 - spread, 1 + spread) for n in f3_incident.CONSTANTS})
    out, seconds = {}, 0.0
    for case in cases():
        seen, log = {}, []
        for subset in needed(case):
            log = play(case, subset, engine, r)  # the last subset is everybody
            seconds += max(x.finish for x in log)
            held = lambda x: max(0.0, STOP_AT_S + STOP_S - max(STOP_AT_S, x.request.arrival)) if (
                case.pause and x.request.arrival < STOP_AT_S + STOP_S and x.first_token > STOP_AT_S) else 0.0
            log = [f3_loop.Timed(x.request.tenant, x.request.arrival, x.request.prompt, x.request.output, x.ttft + held(x),
                                 x.finish + held(x)) for x in log]
            seen[frozenset(subset)] = [(x.arrival, x.ttft) for x in log if x.tenant == VICTIM]
        out[case.name] = seen, log, SERVER
    return out, seconds


def rehearsal(arguments):
    measured, seconds = simulated(*arguments)
    return {**judge(measured), "minutes": seconds / 60}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--plan", action="store_true")
    action.add_argument("--rehearse", action="store_true")
    action.add_argument("--base", type=f3_second.loopback)
    action.add_argument("--score", type=Path, metavar="DIR")
    parser.add_argument("--spread", type=float, default=0.15)
    parser.add_argument("--servers", type=int, default=20)
    parser.add_argument("--model")
    parser.add_argument("--pid", type=int)
    parser.add_argument("--vllm-log", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args(argv)
    if args.plan:
        for case in cases():
            say = lambda t: (f"{t.clients} clients, pause {t.pause:.0f} s" if t.clients else f"{t.rate:.1f}/s" + (f" until {t.stop:.0f} s" if t.stop < LENGTH_S else "")) + f", {t.prompt} → {t.output}"
            print("| " + " | ".join((case.name, *(say(case.loads[t]) if t in case.loads else "" for t in (VICTIM, "CSE", "OPS")))) + " |")
        return 0
    if args.rehearse:
        with ProcessPoolExecutor() as pool:
            results = list(pool.map(rehearsal, [(seed, args.spread) for seed in range(args.servers)]))
        add = lambda pick: dict(sum((Counter(pick(r)) for r in results), Counter()))
        print(json.dumps({"status": "MODELED", "spread": args.spread, "servers": len(results), "verdicts": Counter(r["verdict"] for r in results),
                          **{view: {"scored": sum(r["clear_cause"][view]["scored"] for r in results), "right": add(lambda r: r["clear_cause"][view]["right"])}
                             for view in ("whole", "last 45 s")},
                          "nobody_to_blame": {"scored": sum(r["nobody_to_blame"]["scored"] for r in results), "right": add(lambda r: r["nobody_to_blame"]["right"])},
                          "misses": Counter(f"{c['case']}, {c['view']}: {c['truth']} -> {c['v6']}" for r in results for c in r["cases"] if c["v6"] != c["truth"]),
                          "minutes_of_traffic": [round(min(r["minutes"] for r in results)), round(max(r["minutes"] for r in results))]}, indent=2))
        return 0
    folder = args.score or args.out
    path = folder and folder / "trials.jsonl"
    if args.score:
        result = judge(load(path))
        with (folder / "verdict.json").open("x", encoding="utf-8", newline="\n") as file:
            file.write(json.dumps(result, indent=2, allow_nan=False) + "\n")
        print(json.dumps({name: value for name, value in result.items() if name != "cases"}, indent=2))
        return 0
    if not (args.model and args.pid and args.vllm_log and folder and (kv_tokens := parse_kv_cache_tokens(args.vllm_log))):
        parser.error("--base needs --model, --pid, --out and a --vllm-log that states the KV cache size")
    if path.exists() and not args.resume:
        parser.error(f"{path} is left from a stopped start; use --resume")
    asyncio.run(collect(path, args.base, args.model, args.pid, kv_tokens))
    load(path)  # complete, or it stops here
    (folder / "result.json").write_text(json.dumps({"status": "COMPLETE", "trials": len(trials())}) + "\n", encoding="utf-8")
    return 0


async def collect(path, base, model, pid, kv_tokens):
    """The second test's loop with its checks for visitors, around this test's trials."""
    before, f3_second.measure = f3_second.measure, measure
    try:
        await f3_second.collect(path, base, model, pid, kv_tokens, plan=trials())
    finally:
        f3_second.measure = before


if __name__ == "__main__":
    raise SystemExit(main())
