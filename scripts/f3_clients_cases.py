"""F3 v6 against v5 on harder long incidents (docs/evidence/f3_v6_prereg.md). Simulated servers and random teams: MODELED.

tune / judge   different random incidents for each
slow / seen    v7 against v6: new incidents with slowly growing crowds, and the incidents v6 was judged on
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from functools import partial
import json
from math import inf
from pathlib import Path
from random import Random
from statistics import median
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from enginesim import Engine, Request, quantile, simulate  # noqa: E402
from scripts.f3_cases import TARGET_S, VICTIM  # noqa: E402
from scripts.f3_loop_cases import SHAPES, TEAMS  # noqa: E402
from scripts.f3_shared_cases import right  # noqa: E402
from twinloop import f3_clients, f3_crowds, f3_incident, f3_loop  # noqa: E402
from twinloop.f3_blame import interference  # noqa: E402
from twinloop.f3_shared import named, shares  # noqa: E402

TUNE, JUDGE = range(50_000, 50_300), range(70_000, 70_600)  # 60000 to 60599 are used up: commit b16a782
SLOW, SEEN = range(90_000, 90_600), (*range(60_000, 60_600), *JUDGE)  # for v7: new incidents, and the ones v6 was judged on
METHODS = {"v5": f3_loop, "v6": f3_clients, "v7": f3_crowds}
REPEATS = 3
SICK = 4.0  # every tenth server takes this many times as long for each step, under a light load: nobody is to blame


def incident(seed):
    """steady: random times. changing: the same with sudden changes of the rate. waiting: ask again at once. pausing: read first."""
    r = Random(seed)
    length, teams = r.uniform(120, 420), {}
    for team in TEAMS:
        kind = r.choice(("steady", "changing", "pausing") if team == VICTIM else ("steady", "changing", "waiting", "pausing", "pausing"))
        shape, light = r.choice(SHAPES), team == VICTIM or seed % 10 == 0 or r.random() < 0.4
        if kind in ("steady", "changing"):
            rate = r.uniform(0.3, 3) if light else 18_000 / (shape[0] + 3 * shape[1]) * r.uniform(0.3, 1.3)
            changes = [(0.0, 1.0)] + ([(r.uniform(0, length), r.uniform(0.1, 3)) for _ in range(r.randint(1, 3))] if kind == "changing" else [])
            teams[team] = {"kind": kind, "shape": shape, "rate": rate, "changes": sorted(changes)}
        else:
            clients = r.randint(2, 20) if light else max(2, int(min(443_536 / sum(shape), 900) * r.uniform(0.3, 1.6)))
            teams[team] = {"kind": kind, "shape": shape, "clients": clients, "ramp": r.uniform(0, 0.6) * length,
                           "pause": r.uniform(2, 20) if kind == "pausing" else 0.0}
    if seed >= 80_000:  # for v7: crowds that grow slowly too
        slowly = Random(f"ramp {seed}")
        for plan in teams.values():
            if "ramp" in plan:
                plan["ramp"] = slowly.uniform(0, 0.95) * length
    start = -inf if r.random() < 0.3 else length - r.uniform(45, 120)
    engine = replace(Engine(max_num_seqs=r.choice((512, 2048))),
                     **{n: getattr(Engine, n) * r.uniform(0.85, 1.15) for n in f3_incident.CONSTANTS})
    return length, teams, start, engine


def play(seed, present, repeat=0, slower=1.0):
    """What really happens with only these teams. Every client behaves by its own rule, whoever else is there."""
    length, teams, _, engine = incident(seed)
    engine = replace(engine, **{n: getattr(engine, n) * slower for n in f3_incident.CONSTANTS})
    noise, requests, again = Random(repeat), [], {}

    def ask(team, at, r):  # no two requests of a team are equally long
        prompt, output = teams[team]["shape"]
        return Request(at + noise.uniform(0, 0.004), int(prompt * r.uniform(0.6, 1.4)), max(1, int(output * r.uniform(0.6, 1.4))), team)
    for team in present:
        plan, r = teams[team], Random(f"{seed} {team}")
        if "rate" in plan:
            for (begin, factor), (end, _) in zip(plan["changes"], [*plan["changes"][1:], (length, 0)]):
                at = begin
                while (at := at + r.expovariate(plan["rate"] * factor)) < end:
                    requests.append(ask(team, at, r))
        else:
            requests += [ask(team, i * plan["ramp"] / plan["clients"], r) for i in range(plan["clients"])]
            again[team] = r

    def following(result):
        team = result.request.tenant
        if team in again:
            r, pause = again[team], teams[team]["pause"]
            at = result.finish + (r.expovariate(1 / pause) if pause else r.uniform(0.001, 0.02))
            return ask(team, at, r) if at < length else None
    return simulate(requests, engine, on_finish=following)


def one(seed, versions=("v5", "v6")):
    _, teams, start, engine = incident(seed)
    sick = SICK if seed % 10 == 0 else 1.0

    def ttft(present, slower=1.0):
        return median(quantile([x.ttft for x in play(seed, sorted(present), repeat, slower)
                                if x.request.tenant == VICTIM and x.request.arrival >= start] or [0.0], 0.95) for repeat in range(REPEATS))
    seen = play(seed, TEAMS, slower=sick)  # the run whose log F3 reads. It says whether the incident was slow
    victim = [x.ttft for x in seen if x.request.tenant == VICTIM and x.request.arrival >= start]
    if not victim:
        return None
    everyone, parts = quantile(victim, 0.95), None
    if sick > 1:
        if ttft(TEAMS) > 1 or everyone <= TARGET_S:  # only incidents where the load alone would have been harmless
            return None
        truth = "NON_LOAD"
    elif everyone <= TARGET_S:
        if seed % 4 != 1:  # calm incidents only show false alarms; a quarter of them is enough
            return None
        truth = "OK"
    else:
        rises = interference(TEAMS, lambda s: {t: ttft(s) if t == VICTIM and VICTIM in s else 0.0 for t in s}, dict.fromkeys(TEAMS, TARGET_S))
        parts = {VICTIM: ttft({VICTIM}), **rises["rise_s"][VICTIM]}
        truth = f3_incident.decide(parts, VICTIM)
    rows = [f3_loop.Timed(x.request.tenant, x.request.arrival, x.request.prompt, x.request.output, x.ttft, x.finish) for x in seen]
    known, targets = Engine(max_num_seqs=engine.max_num_seqs), dict.fromkeys(TEAMS, TARGET_S)  # F3 does not know the exact speed
    out = {"seed": seed, "window": start > 0, "truth": truth, "p95": round(everyone, 1), "kinds": [teams[t]["kind"] for t in TEAMS],
           "shares": {t: round(s, 2) for t, s in shares(parts).items()} if parts else {}}
    for name in versions:
        full = METHODS[name].explain(rows, targets, known, start)
        found = full["victims"][VICTIM]
        out[name] = found["answer"]
        out[name + "_shared"] = parts is not None and right(named(VICTIM, found), everyone, parts)
    return {**out, "clients": full["clients"], "factor": full["server_time_factor"]}


def summary(rows):
    clear = [r for r in rows if r["truth"] not in ("OK", "UNSURE", "NON_LOAD")]
    slow = [r for r in rows if r["shares"]]
    count = lambda version, truth: sum(r[version] == truth for r in rows if r["truth"] == truth)
    return {"clear_cause": len(clear), "several_guilty": len(slow) - len(clear),
            "calm": sum(r["truth"] == "OK" for r in rows), "sick_server": sum(r["truth"] == "NON_LOAD" for r in rows),
            **{v: {"right": sum(r[v] == r["truth"] for r in clear), "unsure": sum(r[v] == "UNSURE" for r in clear),
                   "wrong_name": sum(r[v] not in (r["truth"], "UNSURE", "NON_LOAD", "OK") for r in clear),
                   "calm_right": count(v, "OK"), "sick_server_right": count(v, "NON_LOAD"),
                   "with_shared_blame_right": sum(r[v + "_shared"] for r in slow)} for v in METHODS if any(v in r for r in rows)}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("tune", "judge", "slow", "seen"))
    parser.add_argument("--rows", type=Path, required=True, help="write every incident here; a new start goes on from it")
    args = parser.parse_args(argv)
    lines = args.rows.read_text(encoding="utf-8").splitlines() if args.rows.exists() else []
    done = {row["seed"]: row for row in map(json.loads, lines)}
    plan, versions = {"tune": (TUNE, ("v5", "v6")), "judge": (JUDGE, ("v5", "v6")), "slow": (SLOW, ("v6", "v7")), "seen": (SEEN, ("v6", "v7"))}[args.command]
    todo = [seed for seed in plan if seed not in done]
    with ProcessPoolExecutor() as pool, args.rows.open("a", encoding="utf-8", newline="\n") as file:
        for seed, row in zip(todo, pool.map(partial(one, versions=versions), todo)):
            done[seed] = row or {"seed": seed, "skipped": True}
            file.write(json.dumps(done[seed]) + "\n")
            file.flush()
    rows = [r for r in done.values() if not r.get("skipped")]
    print(json.dumps({"status": "MODELED", "whole_incident": summary([r for r in rows if not r["window"]]),
                      "last_minutes": summary([r for r in rows if r["window"]])}, indent=2))


if __name__ == "__main__":
    main()
