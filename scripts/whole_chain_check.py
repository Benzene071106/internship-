"""Draw the episodes of the whole-chain test, and rehearse its decisions on simulated servers (docs/evidence/whole_chain_prereg.md).

    python scripts/whole_chain_check.py plan > docs/evidence/whole_chain_plan.json
    python scripts/whole_chain_check.py rehearse --spread 0.15 --servers 20

--live is for the variant without a restart (docs/evidence/whole_chain_live_prereg.md).
"""
import argparse
from collections import Counter
from dataclasses import replace
import json
from multiprocessing import Pool
from pathlib import Path
import random
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from b200.loadtest import poisson_schedule  # noqa: E402
from enginesim import Engine, Request, simulate  # noqa: E402
from stress import whole_chain as chain  # noqa: E402
from twinloop.f3_incident import CONSTANTS  # noqa: E402
from twinloop.f3_loop import Timed  # noqa: E402
from twinloop.policy_sim import Policy, compare, dispatch  # noqa: E402
from twinloop.studio import parse_scenario  # noqa: E402

SERVER, SEED, LIVE_SEED = Engine(kv_tokens=477_504), 271226, 281226
TEAMS = ("Maths", "Physics", "Biology")
QUIET = ((512, 128, 1.5), (288, 96, 1.0))
RESTART_S, THINK_S = 120, 10  # As measured in the rehearsal: a flooded Gateway takes two minutes to stop.


def capacity(prompt, output):
    """Requests per second that the simulated server finishes when far more arrive."""
    done = simulate([Request(t, prompt, output) for t, _ in poisson_schedule(30, 120, 1)], SERVER)
    return sum(60 <= r.finish < 120 for r in done) / 60


def draw(live=False):
    """Eight floods of 1.5 to 2.2 times what the server can do, and without --live a busy server and a stall. The first draw of this seed."""
    first = LIVE_SEED if live else SEED
    r, episodes = random.Random(first), []
    for index in range(8 if live else 10):
        kind = "flood" if live else {4: "busy", 7: "stall"}.get(index, "flood")
        shape = 16 * r.randint(48, 126), 16 * r.randint(4, 28)
        load = r.uniform(1.5, 2.2) if kind == "flood" else 0.5 if kind == "busy" else 0.3
        loud = TEAMS[index % 3]
        others = r.sample(QUIET, 2)
        loads = {team: (*shape, round(capacity(*shape) * load, 2)) if team == loud else others.pop() for team in TEAMS}
        episodes.append({"name": f"{index + 1} {kind}", "kind": kind, "loud": loud, "loads": loads, "seed": first + 10 * index})
    return episodes


def perturbed(seed, spread):
    r = random.Random(seed)
    return replace(SERVER, kv_tokens=round(SERVER.kv_tokens * r.uniform(1 - spread / 3, 1 + spread / 3)),
                   **{name: getattr(SERVER, name) * r.uniform(1 - spread, 1 + spread) for name in CONSTANTS})


def arrivals(plan, start, stop):
    out = []
    for index, (team, (prompt, output, rate)) in enumerate(plan["loads"].items()):
        begin = chain.CALM_S if plan["kind"] != "stall" and team == plan["loud"] else 0
        out += [(begin + t, prompt, output, team) for t, _ in poisson_schedule(rate, 1500, plan["seed"] + index) if start <= begin + t < stop]
    return sorted(out)


def client(row, result):
    """What `Episode.send` would have noted."""
    return {"team": row[3], "start": row[0], "status": 200 if result else 429, "ttft_s": result.first_token - row[0] if result else None,
            "end": result.finish if result else row[0]}


def episode(plan, server):
    """The chain on a simulated server. Every restart of the Gateway empties it, because vLLM drops what nobody waits for."""
    out = {"name": plan["name"], "begin": 0.0, "looks": [], "history": [], "restored": True}
    last_look = chain.CALM_S + chain.WATCH_S
    rows = arrivals(plan, 0, last_look)
    stalled = plan["kind"] == "stall"

    def frozen(t):  # Server time stands still during a stall.
        return t if not stalled or t < chain.STALL_AT_S else max(chain.STALL_AT_S, t - chain.STALL_S)

    def thawed(t):
        return t + chain.STALL_S if stalled and t >= chain.STALL_AT_S else t
    done = simulate([Request(frozen(t), prompt, output, team) for t, prompt, output, team in rows], server)
    log = [Timed(row[3], row[0], row[1], row[2], thawed(r.first_token) - row[0], thawed(r.finish)) for row, r in zip(rows, done)]
    now, last, name, teams = chain.CALM_S, None, None, None
    while now < last_look:
        seen = [r for r in log if r.finish <= now]
        name = None
        if chain.slow(seen, now):
            said = chain.f3(seen, list(plan["loads"]), now, server.kv_tokens)
            name, teams = chain.blamed(said["v5"]), chain.measured_teams([r for r in seen if r.arrival >= now - chain.LOG_S], now)
            out["looks"].append({"at": now, "answers": said, "blamed": name})
            if name and name == last and teams:
                break
        last = name
        now += chain.LOOK_S + 2
    else:
        return {**out, "requests": [], "end": now}
    out["named"] = {"at": now, "team": name}
    asked, policies = parse_scenario(chain.scenario(teams, name))
    reports = {r["policy"]["name"]: r for r in compare(asked, policies)["policies"]}
    with TemporaryDirectory() as folder:
        chosen, judged = chain.pick(reports, teams, name, folder)
    out["twin"] = {"chosen": chosen, "f2": judged, "predicted": reports[chosen]["teams"] if chosen else None}
    if not chosen:
        return {**out, "requests": [], "end": now}
    up = now + THINK_S + RESTART_S
    back = up + chain.SETTLE_S + chain.HOLD_S + 2
    policy = Policy(chosen, {name: int(chosen.split()[1])})
    requests = [client(row, r) for row, r in zip(rows, done) if row[0] < now]
    requests += [client(*pair) for pair in dispatch(arrivals(plan, up, back), policy, server)]
    again, end = back + 15, back + 15 + chain.BACK_S
    for row, r in dispatch(arrivals(plan, again, end), Policy(), server):
        seen = client(row, r)
        requests.append(seen if r.first_token <= end else {**seen, "ttft_s": None, "end": None})
    out.update(apply={"at": up, "down_s": RESTART_S}, rollback={"at": again, "down_s": 15}, end=end, requests=requests,
               history=[{"action": action, "by": by} for action, by in (("PROPOSED", "a"), ("APPROVED", "b"), ("APPLIED", "c"), ("ROLLED_BACK", "c"))])
    return out


def run(job):
    plan, seed, spread = job
    return seed, plan["name"], episode(plan, perturbed(seed, spread) if spread else SERVER)


def rehearse(plan, servers, spread):
    found = {}
    with Pool() as pool:
        for seed, name, row in pool.imap_unordered(run, [(p, seed, spread) for seed in servers for p in plan]):
            found.setdefault(seed, {})[name] = row
    return {seed: chain.judge(plan, episodes) for seed, episodes in sorted(found.items())}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    parser.add_argument("--live", action="store_true")
    commands.add_parser("plan")
    trial = commands.add_parser("rehearse")
    trial.add_argument("--spread", type=float, default=0.15)
    trial.add_argument("--servers", type=int, default=20)
    trial.add_argument("--first", type=int, default=1, help="the first seed")
    args = parser.parse_args()
    if args.command == "plan":
        plan = json.loads(json.dumps(draw(args.live)))
        found = rehearse(plan, [0], 0)[0]
        expected = {name: {key: row.get(key) for key in ("chosen", "seconds", "ttft_p95_s", "served")} if "marks" in row else {"changes": 0}
                    for name, row in found["episodes"].items()}
        print(json.dumps(chain.finite({"seed": LIVE_SEED if args.live else SEED, "episodes": plan, "expected": expected}), indent=1))
        return
    found = rehearse(chain.load_plan(args.live), range(args.first, args.first + args.servers), args.spread)
    print(Counter(row["verdict"] for row in found.values()))
    for seed, row in found.items():
        print(seed, row["verdict"], row["floods passed"], row["by step"], "wrong", row["wrong team limited"], "touched", row["changed without a culprit"],
              "range", row["only reported: measured inside the twin's range"])
        for name, one in row["episodes"].items():
            if not one["passed"]:
                print("   ", name, one.get("chosen"), [mark for mark, ok in one.get("marks", {}).items() if not ok], one["named"], one.get("ttft_p95_s"))


if __name__ == "__main__":
    main()
