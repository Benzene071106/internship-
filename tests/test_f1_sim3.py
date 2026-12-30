import csv
from pathlib import Path

import pytest

from enginesim import Engine
from twin import f1_sim3 as v3

CELLS = Path(__file__).resolve().parents[1] / "docs/evidence/f1_j11_cells.csv"


def test_only_steps_that_read_a_short_piece_get_cheaper():
    old, new = Engine(), v3.Engine3()
    for step in ((0, 200, 90_000), (1024, 200, 90_000), (8000, 192, 90_000)):
        assert new.step_time(*step) == pytest.approx(old.step_time(*step))
    saved = old.step_time(256, 200, 90_000) - new.step_time(256, 200, 90_000)
    assert saved == pytest.approx(0.75 * 90_000 * old.decode_context_s)


def test_a_queue_that_v2_invents_is_gone():
    with CELLS.open(encoding="utf-8") as file:
        row = next(r for r in csv.DictReader(file) if (r["prompt"], r["output"], r["level"]) == ("606", "540", "5.0"))
    cell = v3.check_cell(row)
    assert float(row["v2_low_s"]) > 40 > 1.1 > cell["simulated_p95_s"]
    assert cell["low_s"] < cell["actual_p95_s"] < cell["high_s"]
