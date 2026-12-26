import asyncio
from pathlib import Path

import pytest

from scripts import f3_second
from scripts import f3_third as third
from scripts.fairness import backend_for
from stress.mock_vllm import app, serve

PLAN = Path(__file__).resolve().parents[1] / "docs/evidence/f3_third_prereg.md"


@pytest.fixture
def few(monkeypatch):
    """Two short trials: a crowd of clients that pause, with and without the victim's neighbour."""
    case = third.Case("pausing 0", {"AIML": third.Team(60, 4, rate=20, stop=1.0), "CSE": third.Team(60, 4, clients=10, ramp=0.2, pause=0.1)})
    monkeypatch.setattr(third, "LENGTH_S", 1.0)
    monkeypatch.setattr(third, "cases", lambda: [case])

    async def gpu():
        return 150_000, 0
    monkeypatch.setattr(f3_second, "gpu", gpu)
    return case


def collect(path, fault=None):
    async def run():
        async with (serve(app(fault_for_prompt=lambda prompt: fault)) if fault else backend_for(None)) as base:
            await third.collect(path, base, "mock", None, 477_504)
    asyncio.run(run())


def test_clients_ask_again_after_their_answer_and_a_trial_is_saved_once(tmp_path, few):
    path, before = tmp_path / "trials.jsonl", f3_second.measure
    collect(path)
    collect(path)  # nothing left to do
    assert f3_second.measure is before and len(path.read_text().splitlines()) == 2
    seen, log, engine = third.load(path)["pausing 0"]
    crowd = sorted((r for r in log if r.tenant == "CSE"), key=lambda r: r.arrival)
    assert len(crowd) > 20 and all(sum(r.arrival <= x.arrival < r.finish for r in crowd) <= 10 for x in crowd)
    assert set(seen) == {frozenset({"AIML"}), frozenset({"AIML", "CSE"})} and all(ttft > 0 for _, ttft in seen[frozenset({"AIML"})])
    assert engine.kv_tokens == 477_504  # what the runner read from the server log


def test_a_failed_request_makes_the_run_invalid_for_good(tmp_path, few):
    with pytest.raises(SystemExit, match="INVALID"):
        collect(tmp_path / "trials.jsonl", "500")
    with pytest.raises(SystemExit, match="INVALID"):
        third.load(tmp_path / "trials.jsonl")


def test_only_a_complete_run_is_scored(tmp_path, few):
    (tmp_path / "trials.jsonl").write_text("")
    with pytest.raises(SystemExit, match="2 trials are missing"):
        third.main(["--score", str(tmp_path)])
    assert not (tmp_path / "verdict.json").exists()


def rows(misses=0, wrong=0, clear=16):
    """`clear` blamed and 8 harmless incidents in each view; v6 misses the first ones."""
    out = []
    for view in ("whole", "last 45 s"):
        for i in range(clear):
            v6 = "OPS" if i < wrong else "UNSURE" if i < wrong + misses else "CSE"
            out.append({"case": f"pausing {i}", "view": view, "truth": "CSE", "v4": "CSE", "v5": "CSE", "v6": v6,
                        "most_requests": "OPS", "most_tokens": "CSE" if i % 4 else "OPS"})
        out += [{"case": f"calm {i}", "view": view, "truth": "OK", **dict.fromkeys(("v4", "v5", "v6", *third.SIMPLE), "OK")} for i in range(8)]
    return out


@pytest.mark.parametrize("change, expected", [({}, "PASS"), ({"misses": 1}, "PASS"), ({"misses": 2}, "FAIL"), ({"wrong": 1}, "FAIL"),
                                              ({"clear": 11}, "INCONCLUSIVE")])
def test_the_marks(change, expected):
    assert third.verdict(rows(**change))["verdict"] == expected


def test_v6_must_beat_the_simple_rules():
    assert third.verdict([{**r, "most_tokens": r["truth"]} for r in rows()])["verdict"] == "FAIL"


def test_the_judge_on_a_simulated_server(monkeypatch):
    some = [c for c in third.cases() if c.name in ("two busy 4", "gone 1", "calm 0", "stopped 0")]
    monkeypatch.setattr(third, "cases", lambda: some)
    result = third.judge(third.simulated(3, 0.15)[0])
    assert [r["truth"] for r in result["cases"]] == [t for t in ("OPS", "CSE", "OK", "NON_LOAD") for _ in range(2)]
    assert all(r["v6"] == r["truth"] for r in result["cases"]) and result["verdict"] == "INCONCLUSIVE"


def test_the_plan_lists_these_cases(capsys):
    third.main(["--plan"])
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == len(third.cases()) and all(line.rstrip("|") in PLAN.read_text(encoding="utf-8") for line in lines)
    assert f"{len(third.trials())} measurements" in PLAN.read_text(encoding="utf-8")
