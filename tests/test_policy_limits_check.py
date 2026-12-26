import json

import pytest

from scripts import policy_limits_check as check
from stress import limits_gpu

RUNS = ("fair-queue", "limits")


def cells(name):
    return json.loads(check.frozen(name).read_text(encoding="utf-8"))["cells"]


def write(folder, name, **changes):
    """The result file of a finished run whose server is exactly the model."""
    repeats = check.fair_queue_gpu.REPEATS if name == "fair-queue" else limits_gpu.REPEATS
    trials = [{**c, "requests": 10, "ok": 10, "failed": 0, **changes} for c in cells(name) for _ in range(repeats)]
    (folder / "result.json").write_text(json.dumps({"rehearsal": False, "trials": trials}), encoding="utf-8")
    return folder


@pytest.mark.parametrize("name", RUNS)
def test_the_frozen_predictions_are_what_the_simulation_says(name):
    assert check.predict(name) == cells(name)


@pytest.mark.parametrize("name", RUNS)
def test_a_server_like_the_model_passes_and_a_much_slower_one_fails(name):
    slow = [{**c, "quiet_ttft_p95_s": 3 * c["quiet_ttft_p95_s"]} for c in cells(name)]
    assert check.judge(name, cells(name), cells(name))["verdict"] == "PASS"
    assert check.judge(name, cells(name), slow)["verdict"] == "FAIL"


def test_a_limit_that_breaks_the_promise_fails_the_choice():
    real = [{**c, "quiet_ttft_p95_s": 3.1} if (c["burst"], c["setting"]) == ("many chats", "128") else c for c in cells("limits")]
    result = check.judge("limits", cells("limits"), real)
    assert not result["conditions"]["choice"] and result["conditions"]["served share"]


def test_a_wrong_share_fails():
    real = [{**c, "served": min(1.0, c["served"] + 0.12)} for c in cells("limits")]
    assert not check.judge("limits", cells("limits"), real)["conditions"]["served share"]


def test_the_weak_spot_of_the_queue_is_reported_but_does_not_decide():
    off = next(c for c in cells("fair-queue") if (c["burst"], c["setting"]) == ("long answers", "off"))
    real = [{**c, "quiet_ttft_p95_s": off["quiet_ttft_p95_s"]} if (c["burst"], c["setting"]) == ("long answers", "on") else c
            for c in cells("fair-queue")]
    result = check.judge("fair-queue", cells("fair-queue"), real)
    assert result["conditions"]["choice"] and [c for c in result["choices"] if not c["good"]][0]["counts"] is False


@pytest.mark.parametrize("name", RUNS)
def test_scores_the_result_file_once(tmp_path, capsys, name):
    write(tmp_path, name)
    assert check.main(["score", name, str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out)["median_error"] == 0
    with pytest.raises(FileExistsError):
        check.main(["score", name, str(tmp_path)])


@pytest.mark.parametrize("name", RUNS)
def test_refuses_a_run_with_failed_requests(tmp_path, name):
    with pytest.raises(SystemExit, match="INVALID"):
        check.load(name, write(tmp_path, name, ok=9, failed=1))


def test_refuses_an_incomplete_run(tmp_path):
    write(tmp_path, "limits")
    result = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    (tmp_path / "result.json").write_text(json.dumps({**result, "trials": result["trials"][:-1]}), encoding="utf-8")
    with pytest.raises(SystemExit, match="incomplete"):
        check.load("limits", tmp_path)
