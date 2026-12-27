"""Shared blame against F3 v4 on cases where two teams are busy (docs/evidence/f3_shared_prereg.md).

tune / judge   simulated servers and random cases, a different set for each. MODELED
predict        answers for the 28 J6 cases, before J6 runs
score          the same J6 file that scores v4
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
import json
from pathlib import Path
from random import Random
from statistics import median
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from enginesim import Request, quantile, simulate
from dataclasses import replace
from scripts import f3_cases
from scripts.f3_cases import CHAT, PREFIX_TOKENS, REPEATS, SERVER, TARGET_S, VICTIM, Case, Load, arrivals, subsets, truth
from twinloop.f3_blame import interference
from twinloop.f3_incident import CONSTANTS, Logged, explain
from twinloop.f3_shared import NAME_SHARE, named, shares

REAL_SHARE = 0.20  # a named team must really have caused this much of the delay
TUNE, JUDGE = range(1000, 1160), range(5000, 5320)


def right(names, everyone_s, parts):
    """The largest measured part is named, and nobody with a small part is. parts: measured seconds."""
    if everyone_s <= TARGET_S:
        return names == ("OK",)
    split = {"SELF" if t == VICTIM else t: s for t, s in shares(parts).items()}
    return max(split, key=split.get) in names and all(split.get(name, 0.0) >= REAL_SHARE for name in names)


def measured_parts(case, p95):
    table = lambda subset: {t: p95.get(frozenset(subset), 0.0) for t in subset}
    rises = interference(case.loads, table, dict.fromkeys(case.loads, TARGET_S))["rise_s"][VICTIM]
    return {VICTIM: p95[frozenset({VICTIM})], **rises}


def random_case(seed):
    r = Random(seed)
    def busy():
        rate = r.randint(30, 160)
        words = r.choice((64, 256, 256, 700, 1500))
        return Load(max(5, min(rate, 90_000 // (2 * (words + PREFIX_TOKENS)))), words, r.choice((32, 128, 300)))
    return Case(f"random-{seed}", {VICTIM: r.choice((CHAT, busy())), "CSE": busy(), "OPS": busy()})


def one(seed):
    """Measure a random case on a server whose constants F3 does not know, then ask v4."""
    r, case = Random(seed + 10_000), random_case(seed)
    engine = replace(SERVER, **{n: getattr(SERVER, n) * r.uniform(0.85, 1.15) for n in CONSTANTS})
    p95 = {}
    for subset in subsets(case):
        values = []
        for repeat in range(REPEATS):
            rows = [Logged(x.request.tenant, x.request.arrival, x.request.prompt, x.request.output, x.ttft) for x in
                    simulate([Request(at + r.uniform(0, 0.004), case.loads[t].words + PREFIX_TOKENS - r.randint(0, 6),
                                      case.loads[t].output, t) for t, at in arrivals(case, subset)], engine)]
            values.append(quantile([x.ttft for x in rows if x.tenant == VICTIM], 0.95))
            if len(subset) == len(case.loads) and repeat == 0:
                log = rows
        p95[frozenset(subset)] = median(values)
    found = explain(log, dict.fromkeys(case.loads, TARGET_S), SERVER)["victims"][VICTIM]
    return found, p95[frozenset(case.loads)], measured_parts(case, p95)


def summary(rows, least=NAME_SHARE):
    slow = [r for r in rows if r[1] > TARGET_S or r[0]["answer"] != "OK"]
    sure = [r for r in slow if r[0]["answer"] != "UNSURE"]
    unsure = [r for r in slow if r[0]["answer"] == "UNSURE"]
    ok = lambda r: right(named(VICTIM, r[0], least), r[1], r[2])
    answered = [r for r in unsure if named(VICTIM, r[0], least) != ("UNSURE",)]
    return {"cases": len(slow), "v4_right": sum(map(ok, sure)), "v4_wrong": sum(not ok(r) for r in sure), "v4_unsure": len(unsure),
            "shared_right_of_unsure": sum(map(ok, answered)), "shared_wrong_of_unsure": sum(not ok(r) for r in answered),
            "names": {n: sum(len(named(VICTIM, r[0], least)) == n for r in answered) for n in (1, 2, 3)}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("tune", "judge", "predict", "score"))
    parser.add_argument("data", type=Path, nargs="?")
    args = parser.parse_args(argv)
    if args.command in ("tune", "judge"):
        with ProcessPoolExecutor() as pool:
            rows = list(pool.map(one, TUNE if args.command == "tune" else JUDGE, chunksize=8))
        out = ({str(t): summary(rows, t) for t in (0.2, 0.25, 0.3, 0.35, 0.4)} if args.command == "tune" else summary(rows))
    else:
        if args.command == "score" and not args.data:
            parser.error("score needs f3_cases.jsonl")
        measured = f3_cases.load(args.data) if args.command == "score" else f3_cases.simulated(0, 0.0)
        out = {}
        for case in f3_cases.cases():
            got = measured[case.name]
            found = explain(got["log"], dict.fromkeys(case.loads, TARGET_S), SERVER)["victims"][VICTIM]
            out[case.name] = {"v4": found["answer"], "shared": named(VICTIM, found),
                              "shares": {t: round(s, 2) for t, s in shares({VICTIM: found["own_s"], **found["rise_s"]}).items()}}
            if args.command == "score" and not case.pause:
                out[case.name]["right"] = right(named(VICTIM, found), got["p95"][frozenset(case.loads)], measured_parts(case, got["p95"]))
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
