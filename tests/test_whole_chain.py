import copy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from enginesim import Engine
from scripts import whole_chain_check as check
from stress import whole_chain as chain
from twinloop.f3_loop import Timed

ROOT = Path(__file__).parents[1]
TEXT = (ROOT / "docs/evidence/whole_chain_prereg.md").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def flood():
    plan = chain.load_plan()[9]
    return plan, check.episode(plan, check.SERVER)


def changed(row, **values):
    row = copy.deepcopy(row)
    for path, value in values.items():
        *way, last = path.split("__")
        spot = row
        for key in way:
            spot = spot[key]
        spot[last] = value
    return row


def test_the_chain_works_on_the_simulated_server(flood):
    found = chain.judge_episode(*flood)
    assert found["passed"], found
    assert found["named"] == "Maths" and not found["wrong team limited"]


def slow_with_limit(row):
    row = copy.deepcopy(row)
    for r in row["requests"]:
        if r["team"] == "Physics" and row["apply"]["at"] < r["start"] < row["rollback"]["at"]:
            r["ttft_s"] = chain.TARGET_S + 1
    return row


def fast_after(row):
    row = copy.deepcopy(row)
    for r in row["requests"]:
        if r["start"] >= row["rollback"]["at"]:
            r["ttft_s"] = 0.1
    return row


@pytest.mark.parametrize("mark, change", [
    ("right team named", lambda row: changed(row, named__team="Physics")),
    ("limit applied", lambda row: {**row, "history": row["history"][:3]}),
    ("limit applied", lambda row: {**row, "history": [{**step, "by": "one person"} for step in row["history"]]}),
    ("F2 judged both loads right", lambda row: changed(row, twin__f2__flood={"verdict": "PASS"})),
    ("others recovered", slow_with_limit), ("slow again after the rollback", fast_after),
    ("settings restored", lambda row: {**row, "restored": False})])
def test_each_mark_can_fail_alone(flood, mark, change):
    plan, row = flood
    found = chain.judge_episode(plan, change(row))
    assert [name for name, ok in found["marks"].items() if not ok] == [mark] and not found["passed"]


def test_a_chain_that_stops_early_is_a_failed_episode_and_no_crash(flood):
    plan, row = flood
    found = chain.judge_episode(plan, {key: row[key] for key in ("name", "begin", "looks", "restored", "requests", "end")} | {"history": []})
    assert not found["passed"] and found["marks"]["settings restored"] and sum(found["marks"].values()) == 1


def test_verdict_needs_seven_floods_and_no_wrong_change(flood):
    plan, row = flood
    plans = [{**plan, "name": f"{i}"} for i in range(8)] + [{**plan, "name": "calm", "kind": "busy"}]
    calm = {"history": [], "looks": []}
    none = {**row, "history": []}

    def verdict(bad=(), calm=calm, wrong=row):
        return chain.judge(plans, {**{f"{i}": wrong if i in bad else row for i in range(8)}, "calm": calm})["verdict"]
    assert verdict() == "PASS" and verdict([0], wrong=none) == "PASS"
    assert verdict([0, 1], wrong=none) == "FAIL"
    assert verdict([0], wrong=changed(row, named__team="Physics")) == "FAIL"  # A limit for an innocent team is never fine.
    assert verdict(calm={"history": row["history"], "looks": []}) == "FAIL"


def test_a_team_without_blame_is_not_named():
    assert chain.blamed({"a": "h", "b": "h", "h": "SELF"}) == "h"
    for answers in ({"a": "h", "h": "a"}, {"a": "NON_LOAD", "h": "OK"}, {"a": "UNSURE"}):
        assert chain.blamed(answers) is None


def test_the_load_is_measured_only_where_the_log_is_complete():
    """20 per second, answered after 30 s: at 60 s the log ends at 30 s, but the rate is still 20."""
    rows = [Timed("a", i / 20, 512, 128, 29.0, i / 20 + 30) for i in range(1200)]
    seen = [r for r in rows if r.finish <= 60]
    assert chain.slow(seen, 60) == {"a"}
    assert chain.measured_teams(seen, 60) == {"a": {"prompt": 512, "output": 128, "rate_per_s": 20.0, "ttft_p95_s": 5.0}}
    assert chain.measured_teams([r for r in rows if r.finish <= 31], 31) is None


def test_a_line_that_is_only_half_written_does_not_stop_the_chain(tmp_path):
    log = tmp_path / "gateway.jsonl"
    assert chain.answered(log) == []
    log.write_text('{"status": "error"}\n{"stat')
    assert chain.answered(log) == []


def test_the_plan_is_the_first_draw_and_the_document_states_it():
    plan = json.loads(chain.PLAN.read_text(encoding="utf-8"))
    assert plan["episodes"] == json.loads(json.dumps(check.draw()))
    assert check.SERVER == Engine(kv_tokens=477_504)
    for episode in plan["episodes"]:
        prompt, output, rate = episode["loads"][episode["loud"]]
        assert f"| {episode['name']} | {episode['loud']} | {prompt} | {output} | {rate} |" in TEXT
    for mark in chain.MARKS:
        assert f"| {mark} |" in TEXT


def test_the_runner_can_call_it():
    text = subprocess.run([sys.executable, "-m", "stress.whole_chain", "--help"], cwd=ROOT, capture_output=True, text=True).stdout
    assert all(option in text for option in ("--out", "--resume", "--base", "--model", "--pid", "--vllm-log"))


def test_the_live_variant_has_its_own_plan_and_two_more_marks(flood, monkeypatch):
    plans = [json.loads(path.read_text(encoding="utf-8")) for path in (chain.PLAN, chain.LIVE_PLAN)]
    assert plans[1]["episodes"] == json.loads(json.dumps(check.draw(live=True))) and {e["kind"] for e in plans[1]["episodes"]} == {"flood"}
    seeds = [{e["seed"] + i for e in plan["episodes"] for i in range(3)} for plan in plans]
    assert not seeds[0] & seeds[1]
    text = (ROOT / "docs/evidence/whole_chain_live_prereg.md").read_text(encoding="utf-8")
    for episode in plans[1]["episodes"]:
        prompt, output, rate = episode["loads"][episode["loud"]]
        assert f"| {episode['name']} | {episode['loud']} | {prompt} | {output} | {rate} |" in text

    monkeypatch.setattr(chain, "LIVE_SETTLE_S", chain.SETTLE_S)  # The simulated episode restarts, and its phases are that short.
    plan, row = flood
    row = changed(row, live=True, apply__down_s=4, rollback__down_s=4)
    assert chain.judge_episode(plan, row)["passed"]
    slow = chain.judge_episode(plan, changed(row, apply__down_s=16))["marks"]
    assert [name for name, ok in slow.items() if not ok] == ["in use at once"]
    lost = copy.deepcopy(row)
    for r in [r for r in lost["requests"] if r["team"] == "Physics" and r["start"] >= row["apply"]["at"]][:3]:
        r["status"] = 502
    assert not chain.judge_episode(plan, lost)["marks"]["nobody cut off"]


def test_it_is_scored_only_when_complete_and_only_once(tmp_path, flood, monkeypatch, capsys):
    with pytest.raises(FileNotFoundError):
        chain.main(["--score", str(tmp_path)])
    plan, row = flood
    monkeypatch.setattr(chain, "load_plan", lambda live=False: [plan])
    (tmp_path / "episodes.jsonl").write_text(json.dumps(row) + "\n")
    (tmp_path / "result.json").write_text("{}")
    assert chain.main(["--score", str(tmp_path)]) == 1  # One flood is not seven.
    assert "TEST identity" in json.loads((tmp_path / "score.json").read_text())["approval"]
    with pytest.raises(FileExistsError):
        chain.main(["--score", str(tmp_path)])
