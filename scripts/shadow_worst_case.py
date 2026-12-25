"""Shadow mode (2.40) on the Gateway log of the worst-case test. Plan and pass marks: docs/evidence/shadow_worst_case_prereg.md.

    python scripts/shadow_worst_case.py --rehearse      # 20 simulated servers. MODELED, never a DGX result
    python scripts/shadow_worst_case.py --score DIR     # once, after stress.worst_case was scored; DIR is its --out folder
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
from random import Random
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from b200.loadtest import poisson_schedule  # noqa: E402
from enginesim import Engine, Request, simulate  # noqa: E402
from twinloop.drift import assess, load_drift_config  # noqa: E402
from twinloop.f3_incident import CONSTANTS  # noqa: E402
from twinloop.models import faster_or_slower  # noqa: E402
from twinloop.shadow import Served, read_served, shadow  # noqa: E402

WINDOW_S = 150.0    # 150 requests of each ordinary team
WRONG = (0.6, 1.5)  # models that must be caught, as in scripts/twin_software_check.py
CHATS, CHAT, RESEARCH, EVALS = ("chat-1", "chat-2"), (512, 128), (1024, 448), (1024, 64)  # as in stress/worst_case.py


def judge(rows, engine, first, hang, back, end):
    """`hang`: when the server was paused. `back`: when the second server had lost the first flood. Epoch seconds."""
    def windows(model):
        return [p for start, stop in ((first, hang), (back, end)) if stop - start >= WINDOW_S
                for p in shadow([r for r in rows if start <= r.arrival < stop], model, window_s=WINDOW_S)
                if p["start"] + WINDOW_S <= stop]  # The last window before the hang holds requests that the hang delayed.
    config = load_drift_config()
    found = {str(scale): assess(windows(faster_or_slower(engine, scale)), config) for scale in (1, *WRONG)}
    states = [f["state"] for f in found.values()]
    verdict = ("INCONCLUSIVE" if "NOT_ENOUGH_DATA" in states else "PASS" if states == ["OK", "DRIFT", "DRIFT"] else "FAIL")
    return {"verdict": verdict, "models": found, "windows": windows(engine)}


def served(engine, seconds, flood, shape, start, join, stop, seed, hang=None):
    """Two ordinary teams and the clients of one flood on a simulated server. A hang delays what was not answered yet."""
    chats = [Request(at, *CHAT, team) for i, team in enumerate(CHATS) for at, _ in poisson_schedule(1.0, seconds, 100 * seed + i)]
    clients = [Request(start + join * i / flood, *shape, "flood") for i in range(flood)]
    again = lambda r: replace(r.request, arrival=r.finish) if r.request.tenant == "flood" and r.finish < stop else None  # noqa: E731
    wait = lambda at: at + (hang[1] - hang[0] if hang and at > hang[0] else 0.0)  # noqa: E731
    return [Served(r.request.tenant, r.request.arrival, r.request.prompt, r.request.output,
                   max(wait(r.first_token) - r.request.arrival, 1e-3), wait(r.finish)) for r in simulate(chats + clients, engine, on_finish=again)]


def rehearsal(job):
    seed, spread = job
    random, ours = Random(3000 + seed), Engine()
    real = replace(ours, **{n: getattr(ours, n) * random.uniform(1 - spread, 1 + spread) for n in CONSTANTS})
    many = lambda shape, load: round(load * ours.kv_tokens / sum(shape))  # noqa: E731
    one = served(real, 900, many(RESEARCH, 1.25), RESEARCH, 240, 300, 720, seed, (720, 900))
    two = served(real, 1500, many(EVALS, 0.75), EVALS, 600, 0, 900, seed + 50)
    rows = one + [replace(r, arrival=r.arrival + 2000, finish=r.finish + 2000) for r in two]
    return judge(rows, ours, 0, 720, 2000, 3500)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--rehearse", action="store_true")
    action.add_argument("--score", type=Path, metavar="DIR")
    parser.add_argument("--spread", type=float, default=0.15)
    args = parser.parse_args(argv)
    if args.rehearse:
        with ProcessPoolExecutor() as pool:
            results = list(pool.map(rehearsal, [(seed, args.spread) for seed in range(20)]))
        for r in results:
            print(r["verdict"], *(f"{name}: {m['state']} {m.get('median_ape', 1):.0%} {m.get('coverage', 0):.0%} of {m['pairs']}, {m['outside_region']} not judged;"
                                  for name, m in r["models"].items()))
        print({v: sum(r["verdict"] == v for r in results) for v in ("PASS", "FAIL", "INCONCLUSIVE")})
        return 0
    if not (args.score / "score.json").is_file():
        parser.error("the worst-case test is scored first")
    result = json.loads((args.score / "result.json").read_text(encoding="utf-8"))
    if result["rehearsal"] or result["scale"] != 1:
        parser.error("this was a rehearsal")
    marks, folder = result["marks"], args.score / result["folder"]
    logs = [folder / "gateway.jsonl", *folder.glob("attack/**/gateway.jsonl")]  # An attack loads the same server.
    found = judge(read_served(logs), Engine(kv_tokens=result["kv_tokens"]), result["lane"]["events"][0]["start"],
                  marks["hang-in-overload"]["start"], marks["crash-in-overload"]["end"],
                  max(at for at, _, _ in result["outcomes"]))
    with (args.score / "shadow.json").open("x", encoding="utf-8", newline="\n") as file:
        file.write(json.dumps(found, indent=2, allow_nan=False) + "\n")
    print(json.dumps({k: v for k, v in found.items() if k != "windows"}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
