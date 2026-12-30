"""The extra about v7 on the files that the third F3 test writes."""
from dataclasses import asdict
import json

import pytest

from scripts import f3_crowds_dgx as extra
from scripts import f3_second, f3_third


def test_v7_answers_once_and_only_after_v6_has_its_verdict(tmp_path, monkeypatch):
    some = [c for c in f3_third.cases() if c.name in ("two busy 4", "calm 0", "stopped 0")]
    monkeypatch.setattr(f3_third, "cases", lambda: some)
    simulated = f3_third.simulated(3, 0.15)[0]
    with (tmp_path / "trials.jsonl").open("w") as file:
        for case, subset, repeat in f3_third.trials():
            seen, log, engine = simulated[case.name]
            file.write(json.dumps({"key": f3_second.key(case, subset, repeat), "failed": 0, "kv_tokens": engine.kv_tokens,
                                   "ttft": seen[frozenset(subset)], "log": [asdict(r) for r in log]}) + "\n")
    with pytest.raises(SystemExit, match="no verdict yet"):
        extra.main([str(tmp_path)])
    f3_third.main(["--score", str(tmp_path)])
    before = (tmp_path / "verdict.json").read_bytes()
    extra.main([str(tmp_path)])
    found = json.loads((tmp_path / "f3_v7.json").read_text())
    assert found["scored"] == 6 and found["right"]["v7"] == 6 and not found["wrong_name_by_v7"]
    assert [r["v7"] for r in found["cases"]] == ["OPS"] * 2 + ["OK"] * 2 + ["NON_LOAD"] * 2
    assert (tmp_path / "verdict.json").read_bytes() == before
    with pytest.raises(SystemExit, match="already"):
        extra.main([str(tmp_path)])
