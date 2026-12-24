"""F3 v5 against v4 on long incidents (docs/evidence/f3_v5_prereg.md). Simulated servers and random teams: MODELED.

tune / judge   different random incidents for each
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
from random import Random
from statistics import median
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from enginesim import Engine, Request, quantile, simulate  # noqa: E402
from scripts.f3_cases import TARGET_S, VICTIM  # noqa: E402
from scripts.f3_shared_cases import right  # noqa: E402
from twinloop import f3_incident, f3_loop  # noqa: E402
from twinloop.f3_blame import interference  # noqa: E402
from twinloop.f3_shared import named, shares  # noqa: E402

TUNE, JUDGE = range(20_000, 20_240), range(30_000, 30_480)
TEAMS, REPEATS = (VICTIM, "CSE", "OPS"), 3
SHAPES = ((128, 64), (256, 128), (512, 128), (1024, 448), (2048, 256), (512, 512), (3000, 64))


def incident(seed):
    """Random teams. steady: requests at random times. waiting: clients that ask again at once. pausing: they read first."""
    r = Random(seed)
    length, teams = r.uniform(120, 420), {}
    for team in TEAMS:
        kind = r.choice(("steady", "steady", "pausing")) if team == VICTIM else r.choice(("steady", "waiting", "waiting", "pausing"))
        shape = r.choice(SHAPES)
        if kind == "steady":
            teams[team] = (kind, shape, r.uniform(0.3, 3) if team == VICTIM or r.random() < 0.5 else 18_000 / (shape[0] + 3 * shape[1]) * r.uniform(0.3, 1.3), 0.0)
        else:
            full = 443_536 / sum(shape)
            clients = r.randint(2, 20) if team == VICTIM or r.random() < 0.3 else max(2, int(min(full, 900) * r.uniform(0.3, 1.6)))
            teams[team] = (kind, shape, clients, r.uniform(0, 0.6) * length)
    start = float("-inf") if r.random() < 0.5 else length - r.uniform(45, 120)
    engine = replace(Engine(max_num_seqs=r.choice((512, 2048))),
                     **{n: getattr(Engine, n) * r.uniform(0.85, 1.15) for n in f3_incident.CONSTANTS})
    return length, teams, start, engine


def play(seed, present, repeat=0):
    """What really happens with only these teams. Every client behaves by its own rule, whoever else is there."""
    length, teams, _, engine = incident(seed)
    requests, pauses = [], {}
    for team in present:
        kind, shape, size, ramp = teams[team]
        r = Random(f"{seed} {team}")
        if kind == "steady":
            at = 0.0
            while (at := at + r.expovariate(size)) < length:
                requests.append(Request(at, *shape, team))
        else:
            requests += [Request(i * ramp / size, *shape, team) for i in range(size)]
            pauses[team] = (lambda r=r: r.uniform(0.001, 0.02)) if kind == "waiting" else (lambda r=r: r.expovariate(1 / 5))
    noise = Random(repeat)
    requests = [replace(q, arrival=q.arrival + noise.uniform(0, 0.004)) for q in requests]

    def again(result):
        q = result.request
        if q.tenant in pauses and (at := result.finish + pauses[q.tenant]()) < length:
            return replace(q, arrival=at)
    return simulate(requests, engine, on_finish=again)


def one(seed):
    _, _, start, engine = incident(seed)

    def ttft(present):
        return median(quantile([x.ttft for x in results if x.request.tenant == VICTIM and x.request.arrival >= start] or [0.0], 0.95)
                      for results in (play(seed, sorted(present), repeat) for repeat in range(REPEATS)))
    everyone = ttft(TEAMS)
    if everyone <= TARGET_S and seed % 4:  # calm incidents only show false alarms; a quarter of them is enough
        return None
    rises = interference(TEAMS, lambda s: {t: ttft(s) if t == VICTIM and VICTIM in s else 0.0 for t in s}, dict.fromkeys(TEAMS, TARGET_S))
    parts = {VICTIM: ttft({VICTIM}), **rises["rise_s"][VICTIM]}
    truth = "OK" if everyone <= TARGET_S else f3_incident.decide(parts, VICTIM)
    rows = [f3_loop.Timed(x.request.tenant, x.request.arrival, x.request.prompt, x.request.output, x.ttft, x.finish)
            for x in play(seed, TEAMS)]
    known = Engine(max_num_seqs=engine.max_num_seqs)  # F3 knows the server's settings, not its exact speed
    targets = dict.fromkeys(TEAMS, TARGET_S)
    v4 = f3_incident.explain([r for r in rows if r.arrival >= start], targets, known)["victims"].get(VICTIM)
    full = f3_loop.explain(rows, targets, known, start)
    v5 = full["victims"].get(VICTIM)
    if v4 is None:
        return None
    return {"seed": seed, "window": start > 0, "truth": truth, "shares": {t: round(s, 2) for t, s in shares(parts).items()}, "p95": round(everyone, 1),
            "waiting": full["waits_for_answers"], "kinds": {t: k[0] for t, k in incident(seed)[1].items()},
            "v4": v4["answer"], "v5": v5["answer"], "v4_shared": right(named(VICTIM, v4), everyone, parts), "v5_shared": right(named(VICTIM, v5), everyone, parts)}


def summary(rows):
    clear = [r for r in rows if r["truth"] not in ("OK", "UNSURE")]
    calm = [r for r in rows if r["truth"] == "OK"]
    slow = [r for r in rows if r["truth"] != "OK"]
    return {"clear_cause": len(clear), "calm": len(calm), "several_guilty": len(slow) - len(clear),
            **{v: {"right": sum(r[v] == r["truth"] for r in clear), "unsure": sum(r[v] == "UNSURE" for r in clear),
                   "non_load": sum(r[v] == "NON_LOAD" for r in clear), "calm_right": sum(r[v] == "OK" for r in calm),
                   "with_shared_blame_right": sum(r[v + "_shared"] for r in slow)} for v in ("v4", "v5")}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("tune", "judge"))
    parser.add_argument("--rows", type=Path, help="write every incident here")
    args = parser.parse_args(argv)
    with ProcessPoolExecutor() as pool:
        rows = [r for r in pool.map(one, TUNE if args.command == "tune" else JUDGE, chunksize=4) if r]
    if args.rows:
        args.rows.write_text("\n".join(map(json.dumps, rows)) + "\n", encoding="utf-8")
    print(json.dumps({"status": "MODELED", "whole_incident": summary([r for r in rows if not r["window"]]),
                      "last_minutes": summary([r for r in rows if r["window"]])}, indent=2))


if __name__ == "__main__":
    main()
