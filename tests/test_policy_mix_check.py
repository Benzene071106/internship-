from dataclasses import replace
import json

import pytest

from scripts import policy_mix_check as check
from scripts.f3_cases import SERVER


def mixes(name):
    return json.loads(check.frozen(name).read_text(encoding="utf-8"))["mixes"]


def as_measured(predictions, factor=1.0):
    return {(m["case"], frozenset(m["teams"])): {t: p["ttft_p95_s"] * factor for t, p in m["teams"].items()} for m in predictions}


def test_the_frozen_j6_predictions_are_what_the_simulation_says():
    assert check.predict("j6") == mixes("j6")


@pytest.mark.parametrize("name", check.RUNS)
def test_a_server_like_the_model_passes_and_a_much_slower_one_fails(name):
    result = check.judge(mixes(name), as_measured(mixes(name)))
    assert result["simulation_2_14"]["verdict"] == result["choice_2_15"]["verdict"] == "PASS"
    assert check.judge(mixes(name), as_measured(mixes(name), 2.0))["simulation_2_14"]["verdict"] == "FAIL"


def test_naming_the_wrong_team_fails_the_choice():
    real = as_measured(mixes("j6"))
    for case in {m["case"] for m in mixes("j6")}:  # What helps in the simulation hurts here.
        a, b = frozenset({"AIML", "CSE"}), frozenset({"AIML", "OPS"})
        real[case, a]["AIML"], real[case, b]["AIML"] = real[case, b]["AIML"], real[case, a]["AIML"]
    result = check.judge(mixes("j6"), real)["choice_2_15"]
    assert result["verdict"] == "FAIL" and result["right"]["simulation"] == 0


def write(folder, name, change=lambda rows: rows):
    """A finished run in the files that the F3 scripts leave, with one wait per team."""
    data = folder / "run" / ("f3_cases.jsonl" if name == "j6" else "trials.jsonl")
    data.parent.mkdir()
    (folder / "manifest.json").write_text('{"status": "completed"}', encoding="utf-8")
    (data.parent / "result.json").write_text('{"status": "COMPLETE"}', encoding="utf-8")
    with data.open("w", encoding="utf-8") as file:
        for m in mixes(name):
            rows = change([{"tenant": t, "ttft": p["ttft_p95_s"]} for t, p in m["teams"].items() for _ in range(p["requests"])])
            for i in range(3):
                file.write(json.dumps({"case": m["case"], "subset": list(m["teams"]), "repeat": i, "rows": rows} if name == "j6" else
                                      {"key": f"{m['case']}|{'+'.join(m['teams'])}|{i}", "log": rows}) + "\n")
    return data


@pytest.mark.parametrize("name", check.RUNS)
def test_scores_the_files_of_both_runs_but_only_after_f3(tmp_path, capsys, name):
    data, verdict = write(tmp_path, name), tmp_path / "verdict.json"
    with pytest.raises(SystemExit):
        check.main(["score", name, str(data), "--f3-verdict", str(verdict)])
    assert "F3 is scored first" in capsys.readouterr().err
    verdict.write_text("{}", encoding="utf-8")
    assert check.main(["score", name, str(data), "--f3-verdict", str(verdict)]) == 0
    assert json.loads(capsys.readouterr().out)["simulation_2_14"]["median_error"] == 0


@pytest.mark.parametrize("change", [lambda rows: rows[1:], lambda rows: [{**rows[0], "ttft": None}, *rows[1:]]])
def test_refuses_another_plan_and_failed_requests(tmp_path, change):
    with pytest.raises(SystemExit, match="INVALID"):
        check.load("j6", write(tmp_path, "j6", change), mixes("j6"))


def test_refuses_a_run_that_did_not_complete(tmp_path):
    data = write(tmp_path, "j6")
    (tmp_path / "manifest.json").write_text('{"status": "disturbed"}', encoding="utf-8")
    with pytest.raises(SystemExit, match="manifest"):
        check.load("j6", data, mixes("j6"))


def test_a_frozen_prediction_is_never_overwritten():
    with pytest.raises(FileExistsError):
        check.main(["predict", "j6"])


def test_a_slower_server_gives_longer_waits():
    slow = check.predict("j6", replace(SERVER, token_s=2 * SERVER.token_s), replays=1)
    assert slow[1]["teams"]["CSE"]["ttft_p95_s"] > mixes("j6")[1]["teams"]["CSE"]["ttft_p95_s"]
