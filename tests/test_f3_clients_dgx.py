"""The DGX marks of F3 v6 with invented answers. The method itself is tested in test_f3_clients.py."""
import json

import pytest

from scripts import f3_clients_dgx as dgx
from scripts import f3_second
from stress import worst_case
from twinloop.f3_loop import Timed


def answers(monkeypatch, by_log):
    monkeypatch.setattr(dgx.f3_clients, "explain", lambda rows, targets, engine, start=0: {
        "clients": {}, "server_time_factor": 1.0, "victims": {t: {"answer": by_log(rows, start)} for t in targets}})


@pytest.mark.parametrize("wrong, verdict", [(0, "PASS"), (1, "PASS"), (2, "FAIL")])
def test_second_test_needs_95_percent_of_the_clear_cases(monkeypatch, wrong, verdict):
    answers(monkeypatch, lambda log, start: log)
    clear, several = f3_second.clear_cases(), f3_second.open_cases()
    cases = [{"case": c.name, "truth": "OPS", "f3": "OPS", "f3_v5": "CSE"} for c in clear + several]
    logs = {c.name: ({}, "CSE" if i < wrong or i >= len(clear) else "OPS", None) for i, c in enumerate(clear + several)}
    found = dgx.second(logs, cases)
    assert found["verdict"] == verdict and found["scored"] == len(clear) and len(found["cases"]) == len(cases)
    assert found["right"] == {"v4": len(clear), "v5": 0, "v6": len(clear) - wrong}


@pytest.mark.parametrize("late, verdict", [("evals", "PASS"), ("UNSURE", "FAIL")])
def test_worst_case_needs_both_floods_and_is_judged_once(tmp_path, monkeypatch, late, verdict):
    answers(monkeypatch, lambda rows, start: "research" if start == 100 and max(r.arrival for r in rows) < 200 else late)
    marks = {"creeping-overload": {"start": 100}, "hang-in-overload": {"start": 200}, "sudden-flood": {"start": 300, "end": 400}}
    (tmp_path / "result.json").write_text(json.dumps({"marks": marks, "kv_tokens": 443_536, "folder": "run"}))
    (tmp_path / "score.json").write_text('{"verdict": "FAIL"}')
    monkeypatch.setattr(dgx.f3_loop, "read_log", lambda path: [Timed(t, at, 9, 9, 0.1, at + 1) for t in worst_case.TENANTS for at in (150, 250, 350)])
    dgx.main(["worst", str(tmp_path)])
    assert json.loads((tmp_path / "f3_v6.json").read_text())["verdict"] == verdict
    with pytest.raises(FileExistsError):
        dgx.main(["worst", str(tmp_path)])
    (tmp_path / "score.json").write_text('{"verdict": "NOT SCORED"}')
    with pytest.raises(SystemExit):
        dgx.main(["worst", str(tmp_path)])
