import json
import math
from pathlib import Path

import pytest

from b200 import f1_clean_sweep as job
from scripts import f2_v5_score as score, j12_draw
from twinloop import f2_v4 as v4, f2_v5 as v5

ROOT = Path(__file__).resolve().parents[1]
CONFIG, KV = v4.load_config(), score.STARTUP_KV


def test_v5_changes_only_the_upper_ends_it_may_change():
    for level, random_arrivals, changed in ((2.0, True, {"ttft", "itl"}), (200, False, {"ttft"}), (20, False, set())):
        old, new = (v.predict(1024, 448, level, CONFIG, KV, random_arrivals=random_arrivals) for v in (v4, v5))
        assert {m for m in old if old[m] != new[m]} == changed
        assert all(new[m].lower == old[m].lower and new[m].point == old[m].point and new[m].upper <= old[m].upper for m in old)
    raw = v4.raw_random(1024, 448, 2.0, v4.Engine(kv_tokens=KV))
    new = v5.predict(1024, 448, 2.0, CONFIG, KV, random_arrivals=True)
    assert all(new[m].upper == pytest.approx(raw[m].upper * 1.1) for m in raw)


def test_the_cells_are_the_public_draw_and_ask_the_new_answers():
    assert j12_draw.main([]) == 0
    cells = job.schedule(KV, "K")
    earlier = {c.shape for t in "ABCDEFGHIJ" for c in job.schedule(KV, t)} | j12_draw.SEALED
    assert len({c.shape for c in cells}) == len({c.seed for c in cells}) == len(cells) == 24 and not {c.shape for c in cells} & earlier
    assert all(j12_draw.added(c.shape, c.rate, CONFIG) for c in cells)


@pytest.fixture(scope="module")
def rows():
    return score.judgements("K", CONFIG, KV)


def test_the_plan_shows_the_estimates_of_the_code(rows):
    assert score.table(rows) in (ROOT / "docs/evidence/f2_v5_prereg.md").read_text(encoding="utf-8")


def values(rows, value):
    result = {}
    for row in rows:
        result.setdefault(row["cell"], {})[row["metric"]] = value(row)
    return result


def test_scorer_passes_covered_values_and_fails_slow_or_failed_ones(rows):
    good = values(rows, lambda r: r["upper_s"] * 0.95)
    result = score.verdicts("K", good, rows)["random"]
    assert result["verdict"] == "PASS" and result["added"] == result["added_right"] >= 24 and result["values"] == 48
    slow = score.verdicts("K", values(rows, lambda r: r["v4_upper_s"]), rows)["random"]
    assert slow["verdict"] == "FAIL" and slow["wrong_pass"] > 0 and slow["v4_wrong_pass"] == 0
    good[rows[0]["cell"]] = {"ttft": math.inf, "itl": math.inf}
    failed = score.verdicts("K", good, rows)["random"]
    assert failed["covered"] == 46 and failed["verdict"] == "FAIL"
    json.dumps(failed, allow_nan=False)


def test_j11_is_read_for_random_and_heavy_load_only():
    found = score.judgements("J", CONFIG, KV)
    count = [(r["group"], r["metric"]) for r in found]
    assert {k: count.count(k) for k in count} == {("random", "ttft"): 54, ("random", "itl"): 54, ("heavy", "ttft"): 36}
    result = score.verdicts("J", values(found, lambda r: r["upper_s"] * 0.95), found)
    assert [r["verdict"] for r in result.values()] == ["PASS", "PASS"]
