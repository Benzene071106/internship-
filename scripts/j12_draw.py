"""Draw the cells of tier K (DGX job J12, docs/evidence/f2_v5_prereg.md) from a public seed.

    python scripts/j12_draw.py [--write]    exit 1 if configs/j12_cells.json is not this draw

24 new shapes with random arrivals, one rate and one arrival seed each: J8, J9 and J11 use one seed for all cells. A draw is kept only if F2 v5 says PASS to a target of 3 s, 5 s, 50 ms or 100 ms
where v4 says BORDERLINE: those are the answers that v5 adds, so this is where it can be wrong.
"""
import argparse
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from b200.f1_clean_sweep import CELLS_K, schedule  # noqa: E402
from b200.loadtest import poisson_schedule  # noqa: E402
from scripts.j11_draw import ENOUGH, KV, WINDOW, finished, log_uniform, text  # noqa: E402
from scripts.j11_f2_score import SLO  # noqa: E402
from twinloop import f2_v4 as v4, f2_v5 as v5  # noqa: E402

SEED, CELLS, SEALED = 83, 24, {(1024, 256), (512, 128)}


def added(shape, rate, config):
    """The (metric, target) pairs that v5 passes and v4 leaves open."""
    old, new = (v.predict(*shape, rate, config, KV, random_arrivals=True) for v in (v4, v5))
    return [(m, t) for m, targets in SLO.items() for t in targets if v4.judge(old[m], t) == "BORDERLINE" and v4.judge(new[m], t) == "PASS"]


def draw():
    rng, config = random.Random(SEED), v4.load_config()
    taken = SEALED | {cell.shape for tier in "ABCDEFGHIJ" for cell in schedule(KV, tier)}
    cells = []
    while len(cells) < CELLS:
        shape = log_uniform(rng, 384, 2048), log_uniform(rng, 64, 640)
        share = rng.uniform(0.2, 1.0)
        if shape in taken:
            continue
        highest = max(finished(shape, round(load * KV / sum(shape))) for load in (0.25, 0.5, 0.75, 1.0, 1.5)) / WINDOW
        rate = round(share * highest, 2)
        if sum(1 for _ in poisson_schedule(rate, WINDOW, SEED * 100 + len(cells))) >= ENOUGH["rate"] and added(shape, rate, config):
            taken.add(shape)
            cells.append({"shape": shape, "ratio": round(rate / highest, 3), "rate": rate, "clients": None, "seed": SEED * 100 + len(cells)})
    return {"seed": SEED, "cells": cells}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--write", action="store_true")
    drawn = text(draw())
    if parser.parse_args(argv).write:
        CELLS_K.write_text(drawn, encoding="utf-8", newline="\n")
    return 0 if CELLS_K.exists() and CELLS_K.read_text(encoding="utf-8") == drawn else 1


if __name__ == "__main__":
    raise SystemExit(main())
