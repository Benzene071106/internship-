from dataclasses import asdict
import json

import pytest

from scripts import shadow_worst_case as check


def test_good_model_passes_and_wrong_ones_are_caught():
    result = check.rehearsal((3, 0.15))
    assert result["verdict"] == "PASS"
    assert [m["state"] for m in result["models"].values()] == ["OK", "DRIFT", "DRIFT"]
    assert any(p["outside"] for p in result["windows"])  # the floods


def test_too_little_traffic_gives_no_verdict():
    rows = check.served(check.Engine(), 300, 0, check.EVALS, 0, 0, 0, 1)
    assert check.judge(rows, check.Engine(), 0, 300, 1000, 1000)["verdict"] == "INCONCLUSIVE"


def test_scores_the_folder_of_the_worst_case_test_after_that_test_was_scored(tmp_path, capsys):
    one = check.served(check.Engine(), 600, 0, check.EVALS, 0, 0, 0, 1)
    rows = one + [check.replace(r, arrival=r.arrival + 2000, finish=r.finish + 2000) for r in one]
    (tmp_path / "run-1").mkdir()
    (tmp_path / "run-1/gateway.jsonl").write_text("".join(json.dumps({
        "group": r.team, "status": "ok", "ts_start": r.arrival, "prompt_tokens": r.prompt, "output_tokens": r.output,
        "ttft_s": r.ttft, "e2e_s": r.finish - r.arrival}) + "\n" for r in rows), encoding="utf-8")
    (tmp_path / "result.json").write_text(json.dumps({
        "folder": "run-1", "scale": 1.0, "rehearsal": False, "kv_tokens": asdict(check.Engine())["kv_tokens"],
        "lane": {"events": [{"start": 0}]}, "outcomes": [[2600, "chat-1", 200]],
        "marks": {"hang-in-overload": {"start": 600}, "crash-in-overload": {"end": 2000}}}), encoding="utf-8")
    with pytest.raises(SystemExit):
        check.main(["--score", str(tmp_path)])
    assert "scored first" in capsys.readouterr().err
    (tmp_path / "score.json").write_text("{}", encoding="utf-8")
    assert check.main(["--score", str(tmp_path)]) == 0
    assert json.loads((tmp_path / "shadow.json").read_text(encoding="utf-8"))["verdict"] == "PASS"
    with pytest.raises(FileExistsError):  # Once.
        check.main(["--score", str(tmp_path)])
