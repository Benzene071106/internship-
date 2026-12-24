"""Draw the cells of tier J (DGX job J11). Plan: docs/evidence/j11_prereg.md.

    python scripts/j11_draw.py            # exit code 1 if configs/j11_cells.json is not this draw
    python scripts/j11_draw.py --write

18 shapes nobody has measured, six loads each. A fixed seed draws them, so nobody picked an easy or a hard one. The simulator
is used for two things only: a shape's highest rate, and leaving out loads that finish too few requests for a p95. No
latency is printed or used here.
"""
import argparse
import json
import math
from pathlib import Path
import random
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from b200.f1_clean_sweep import CELLS_J, schedule  # noqa: E402
from b200.loadtest import poisson_schedule  # noqa: E402
from enginesim import Engine, closed_loop, measured_window  # noqa: E402

SEED, SHAPES, KV, WINDOW = 79, 18, 443_536, 240
RATES = ((0.2, 7 / 15), (7 / 15, 11 / 15), (11 / 15, 1.0))  # one from each third, as a share of the highest rate
LOADS = ((0.05, 0.45), (0.5, 1.0), (1.0, 2.0))  # fixed clients, as a share of the KV capacity
ENOUGH = {"rate": 150, "clients": 300}  # finished requests; a cell needs 100 and 200


def finished(shape, clients):
    return len(measured_window(closed_loop([(clients, *shape)], Engine(kv_tokens=KV), duration=WINDOW), 0, WINDOW))


def log_uniform(rng, low, high):
    return round(math.exp(rng.uniform(math.log(low), math.log(high))))


def draw():
    rng = random.Random(SEED)
    taken = {cell.shape for tier in "ABCDEFGHI" for cell in schedule(KV, tier)}
    cells, shapes = [], []
    while len(shapes) < SHAPES:
        shape = log_uniform(rng, 384, 2048), log_uniform(rng, 64, 640)
        if shape in taken:
            continue
        taken.add(shape)
        shapes.append(shape)
        highest = max(finished(shape, round(load * KV / sum(shape))) for load in (0.25, 0.5, 0.75, 1.0, 1.5)) / WINDOW
        for low, high in RATES:
            while True:
                rate = round(rng.uniform(low, high) * highest, 2)
                if sum(1 for _ in poisson_schedule(rate, WINDOW, SEED)) >= ENOUGH["rate"]:
                    break
            cells.append({"shape": shape, "ratio": round(rate / highest, 3), "rate": rate, "clients": None})
        for low, high in LOADS:
            while True:
                clients = round(rng.uniform(low, high) * KV / sum(shape))
                if finished(shape, clients) >= ENOUGH["clients"]:
                    break
            cells.append({"shape": shape, "ratio": round(clients * sum(shape) / KV, 3), "rate": None, "clients": clients})
    return {"seed": SEED, "cells": cells}


def text(drawn):
    rows = ",\n".join("    " + json.dumps(cell) for cell in drawn["cells"])
    return f'{{\n  "seed": {drawn["seed"]},\n  "cells": [\n{rows}\n  ]\n}}\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--write", action="store_true")
    drawn = text(draw())
    if parser.parse_args(argv).write:
        CELLS_J.write_text(drawn, encoding="utf-8", newline="\n")
    return 0 if CELLS_J.exists() and CELLS_J.read_text(encoding="utf-8") == drawn else 1


if __name__ == "__main__":
    raise SystemExit(main())
