"""Simulation only: when does F2 v4 wrongly answer PASS for fixed clients at light load, and what makes it answer BORDERLINE?

Run: python scripts/f2_light_study.py   (about a minute on 4 cores). Findings: docs/evidence/f2_light_prereg.md.
v4 is asked about random shapes. The "real" server is the simulator with changed step times or prompt lengths.
"""
from collections import Counter
from dataclasses import replace
from multiprocessing import Pool
from pathlib import Path
import random
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from enginesim import Engine, Request, measured_window, quantile, simulate  # noqa: E402
from scripts import f2_v4_fit as fit  # noqa: E402
from scripts.f2_light_score import TARGETS  # noqa: E402
from twinloop import f2_v4 as v4, f2_v4b as v4b  # noqa: E402

COSTS = [name for name in Engine.__dataclass_fields__ if name.endswith("_s")]
SEALED = {(1024, 256), (512, 128)}  # tier G shapes that stay closed
WORLDS = {"exact length": (1, 0, 0), "exact length, 50% slower": (1.5, 0, 0), "exact length, 2x slower": (2, 0, 0),
          "1 token more": (1, 1, 1), "1 token more, 20% slower": (1.2, 1, 1), "0 to 3 more, mixed": (1, 0, 3), "0 to 3 more, mixed, 20% slower": (1.2, 0, 3)}


def real(shape, clients, slower, least, most):
    prompt, output = shape
    engine, rng = Engine(), random.Random(prompt * output)
    engine = replace(engine, **{name: getattr(engine, name) * slower for name in COSTS})

    def send(when):
        return Request(when, prompt + rng.randint(least, most), output)

    done = measured_window(simulate([send(0.0) for _ in range(clients)], engine, on_finish=lambda r: send(r.finish) if r.finish < v4.DURATION else None),
                           0, v4.DURATION)
    return {m: quantile([getattr(r, m) for r in done], 0.95) for m in TARGETS}


def ask(case):
    shape, clients = case
    config = v4.load_config()
    return (v4.raw(*shape, clients, Engine()), {"v4": v4.predict(*shape, clients, config), "v4b": v4b.predict(*shape, clients, config)},
            {name: real(shape, clients, *world) for name, world in WORLDS.items()})


def cases(count=600, seed=7):
    rng, engine = random.Random(seed), Engine()
    while count:
        shape, load = (rng.randint(256, 2045), rng.randint(64, 640)), rng.uniform(0.01, 0.485)
        if shape not in SEALED:
            count -= 1
            yield shape, max(1, round(load * engine.kv_tokens / sum(shape)))


def light():
    with Pool() as pool:
        results = pool.map(ask, list(cases()), chunksize=4)
    print(f"light load, {len(results)} random shapes and loads, {2 * len(results)} answers per rule and metric")
    for metric, targets in TARGETS.items():
        for rule in ("v4", "v4b"):
            answers = Counter(v4.judge(e[rule][metric], t) for _, e, _ in results for t in targets)
            print(f"  {metric} {rule}: " + ", ".join(f"{a} {answers[a] / len(results) / 2:.1%}" for a in ("PASS", "BORDERLINE", "RISKY")))
            for world in WORLDS:
                wrong = sum(e[rule][metric].upper <= t < r[world][metric] for _, e, r in results for t in targets)
                above = sum(r[world][metric] > e[rule][metric].upper for _, e, r in results)
                print(f"    {world}: wrong PASS {wrong}, above the upper estimate {above}/{len(results)}")
    margins = v4.load_config()["margins"]
    print(f"  simulated TTFT p95 between 3 and 5 s: {sum(3 < r['ttft'].point <= 5 for r, _, _ in results) / len(results):.0%}")
    for name, (low, high) in (("light", margins["light"]["ttft"]), ("clean-cell", margins["measured"]["ttft"]), ("undisturbed", fit.margins(undisturbed_cells(), "ttft")), ("no", (1, 1))):
        share = sum(r["ttft"].lower * low <= t < r["ttft"].upper * high for r, _, _ in results for t in TARGETS["ttft"])
        print(f"  TTFT BORDERLINE with {name} margins: {share / len(results) / 2:.0%}")


def disturbed():
    """(shape, load) of the tier E cells during which someone else held more GPU memory: docs/evidence/j5_shared_gpu.md."""
    text = (Path(__file__).resolve().parents[1] / "docs/evidence/j5_shared_gpu.md").read_text(encoding="utf-8")
    rows = [[x.strip() for x in line.split("|")[1:-1]] for line in text.splitlines() if re.match(r"\| \d+ \| \d+ \|", line)]
    found = {(f"p{r[0]}_o{r[1]}", float(r[3])) for r in rows if r[6] == "yes"}
    if (len(rows), len(found)) != (25, 18):
        raise ValueError("the tier E table changed")
    return found


def undisturbed_cells():
    bad = disturbed()
    return [c for c in fit.clean_cells() if (c[0], min((0.5, 0.75, 1.0, 1.5, 2.0), key=lambda x: abs(x - c[1]))) not in bad]


def clean(load_cells):
    """The BORDERLINE answers on measured cells, with parts of the range taken away. Margins from the other shapes, as in f2_v4_fit."""
    def share(cells, low=None, high=None):
        borderline = wrong = 0
        for shape, _, measured, r in cells:
            fitted, r = fit.margins([c for c in cells if c[0] != shape], "ttft"), r["ttft"]
            a, b = r.lower * (low or fitted[0]), r.upper * (high or fitted[1])
            borderline += sum(a <= t < b for t in fit.GRID)
            wrong += sum(b <= t < measured["ttft"] for t in fit.GRID)
        return f"BORDERLINE {borderline / len(cells) / len(fit.GRID):.1%}, wrong PASS {wrong}"

    cells = load_cells()
    print(f"{len(cells)} cells, load 0.5 to 2, TTFT margins {fit.margins(cells, 'ttft')}")
    print("  leave one shape out:", fit.left_out(cells, "ttft", fit.GRID))
    for name, args in (("v4", {}), ("without both margins", {"low": 1, "high": 1}), ("without the upper margin", {"high": 1}), ("without the lower margin", {"low": 1})):
        print(f"  {name}: {share(cells, **args)}")
    kept = v4.UPPER_Q, v4.NEARBY
    for name, tail, near in (("p95 only, margins refitted", 0.95, kept[1]), ("no load spread, margins refitted", kept[0], (1.0,))):
        v4.UPPER_Q, v4.NEARBY = tail, near
        v4.raw.cache_clear()
        print(f"  {name}: {share(load_cells())}")
    v4.UPPER_Q, v4.NEARBY = kept
    v4.raw.cache_clear()
    ratios = sorted(((c[2]["ttft"] / c[3]["ttft"].upper, c[0], round(c[1], 2)) for c in cells), reverse=True)
    print("  measured over simulated upper, largest:", ", ".join(f"{r:.3f} ({s} at {load})" for r, s, load in ratios[:6]))


if __name__ == "__main__":
    light()
    clean(fit.clean_cells)
    clean(undisturbed_cells)
