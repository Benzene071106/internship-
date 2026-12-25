import csv
import json

import pytest

from scripts import f1_new_shapes_score as scorer


def rows(random_out=0, fixed_out=0, high=1.45):
    out = {"random": random_out, "fixed": fixed_out, "light": 18}
    return [{"key": f"{kind}{n}", "shape": (500, 100), "kind": kind, "level": 1, "simulated_p95_s": 1.0, "low_s": 0.92, "high_s": high,
             "actual_p95_s": 9.0 if n < out[kind] else 1.0}
            for kind, count in {**scorer.CELLS["J"], "light": 18}.items() for n in range(count)]


@pytest.mark.parametrize(("random_out", "fixed_out", "expected"), [
    (0, 0, "PASS"), (6, 5, "PASS"), (6, 6, "FAIL"),  # 79 and 78 of 90
    (10, 1, "PASS"), (11, 0, "FAIL"),                # 79 of 90 both times, but only 43 of 54 random cells
    (4, 7, "PASS"), (3, 8, "FAIL"),                  # 28 of 36 fixed cells
])
def test_all_three_marks_are_needed_and_light_cells_never_count(random_out, fixed_out, expected):
    result = scorer.verdict("J", rows(random_out, fixed_out))
    assert result["band"] == expected and result["groups"]["all"]["cells"] == 90
    assert result["groups"]["light"] == {"cells": 18, "inside": 0, "median_error": pytest.approx(8 / 9), "below": 0, "above": 18}


def test_wide_bands_are_shown_apart():
    assert scorer.verdict("J", rows(high=3.0))["groups"]["narrow"]["cells"] == 90
    assert "narrow" not in scorer.verdict("J", rows(high=9.0))["groups"]


@pytest.fixture
def sweep(tmp_path, monkeypatch):
    planned = rows()
    monkeypatch.setattr(scorer, "predictions", lambda *_: [{k: v for k, v in row.items() if k != "actual_p95_s"} for row in planned])
    monkeypatch.setattr(scorer, "require_alone", lambda _: None)
    cells = {}
    for row in planned:
        cells[row["key"]] = {"status": "complete", "point": f"{row['key']}.csv"}
        with (tmp_path / f"{row['key']}.csv").open("w", encoding="utf-8", newline="") as file:
            csv.writer(file).writerows([["ttft_p95_s_client", "valid"], ["1.0", "True"]])
    manifest = {"status": "COMPLETE", "settings": {"tier": "J"}, "kv_cache_tokens": 443_536, "cells": cells}

    def write(**changes):
        (tmp_path / "f1_grid_manifest.json").write_text(json.dumps({**manifest, **changes}), encoding="utf-8")
        return tmp_path
    return write, cells


def test_scores_a_folder(sweep, capsys):
    write, _ = sweep
    folder = write()
    assert scorer.main([str(folder), "--json-out", str(folder / "score.json")]) == 0
    assert "band PASS" in (out := capsys.readouterr().out) and "all: 90 of 90 inside" in out
    assert json.loads((folder / "score.json").read_text(encoding="utf-8"))["groups"]["all"]["inside"] == 90


def test_refuses_what_is_not_the_whole_plan(sweep):
    write, cells = sweep
    first = next(iter(cells))
    for changes in ({"status": "INCOMPLETE"}, {"reason": "interrupted"}, {"settings": {"tier": "F"}},
                    {"cells": {key: cell for key, cell in cells.items() if key != first}}):
        with pytest.raises(ValueError, match="nothing is scored"):
            scorer.score(write(**changes))
    folder = write()
    (folder / f"{first}.csv").write_text("ttft_p95_s_client,valid\n1.0,False\n", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid cell"):
        scorer.score(folder)


@pytest.mark.parametrize(("tier", "document"), [("H", "f1_j9_prereg.md"), ("J", "f1_holiday_prereg.md")])
def test_the_document_holds_the_predictions(tier, document):
    text = (scorer.ROOT / "docs/evidence" / document).read_text(encoding="utf-8")
    planned = scorer.predictions(tier, scorer.CLEAN_KV_TOKENS)
    assert all(scorer.table_row(row) in text for row in planned)
    exact = [{**row, "actual_p95_s": row["simulated_p95_s"]} for row in planned]
    assert scorer.verdict(tier, exact)["simulator"] == "PASS"
    slow = [{**row, "actual_p95_s": 1.3 * row["simulated_p95_s"]} for row in planned]
    assert scorer.verdict(tier, slow)["simulator"] == "FAIL"


def test_a_cell_that_failed_by_itself_is_a_miss_on_the_holiday_sweep_and_stops_j9(sweep):
    write, cells = sweep
    first = next(iter(cells))
    failed = {**cells, first: {"status": "invalid"}}
    result = scorer.score(write(cells=failed))
    assert result["groups"]["random"]["inside"] == 53 and result["groups"]["random"]["above"] == 1
    with pytest.raises(ValueError, match="nothing is scored"):
        scorer.score(write(cells=failed, settings={"tier": "H"}))
    with pytest.raises((ValueError, KeyError)):
        scorer.score(write(cells={**cells, first: {"status": "pending"}}))
