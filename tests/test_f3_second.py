import asyncio
import json
from pathlib import Path
import re

import pytest

from enginesim import Engine
from scripts import f3_second as second
from scripts.fairness import backend_for
from stress.mock_vllm import app, serve

PLAN = Path(__file__).resolve().parents[1] / "docs/evidence/f3_second_prereg.md"


@pytest.fixture
def few(monkeypatch):
    """Three short trials, and a GPU whose readings the test can change."""
    plan = [t for t in second.trials() if t[0].name == "calm 0"][:3]
    monkeypatch.setattr(second, "trials", lambda: plan)
    reading = {"gpu": (150_000, 0)}

    async def gpu():
        return reading["gpu"]
    monkeypatch.setattr(second, "gpu", gpu)
    monkeypatch.setattr(second.asyncio, "sleep", lambda seconds, real=asyncio.sleep: real(min(seconds, 0.3)))
    return reading


def collect(path):
    async def run():
        async with backend_for(None) as base:
            await second.collect(path, base, "mock", None, 477_504)
    asyncio.run(run())


def test_a_visitor_stops_the_run_and_the_next_start_goes_on(tmp_path, few, monkeypatch):
    path, measure, calls = tmp_path / "trials.jsonl", second.measure, []

    async def visited(case, subset, *rest):
        calls.append(subset)
        row = await measure(case, subset, *rest)
        if len(calls) == 2:
            few["gpu"] = (150_000, 60)  # computes without taking memory
        return row
    monkeypatch.setattr(second, "measure", visited)
    with pytest.raises(SystemExit, match="PAUSED before trial 2 of 3"):
        collect(path)
    assert len(second.saved(path)) == 1
    with pytest.raises(SystemExit, match="PAUSED: someone"):
        collect(path)
    few["gpu"] = (150_000, 0)
    with path.open("a") as file:
        file.write('{"key": "cut o')  # the process was killed while writing
    collect(path)
    done = second.saved(path)
    assert list(done) == [second.key(*t) for t in second.trials()] and len(calls) == 4
    row = next(iter(done.values()))
    assert row["failed"] == 0 and min(row["ttft"]) > 0 and row["log"][0]["prompt"] and row["log"][0]["tenant"] in ("AIML", "CSE", "OPS")


def test_memory_that_moves_during_a_trial_drops_it(tmp_path, few, monkeypatch):
    async def visited(*_):
        few["gpu"] = (158_000, 0)
        await asyncio.sleep(0.3)
        await asyncio.sleep(0.3)
        few["gpu"] = (150_000, 0)
        return {"failed": 1, "ttft": [], "log": []}
    monkeypatch.setattr(second, "measure", visited)
    with pytest.raises(SystemExit, match="PAUSED before trial 1"):
        collect(tmp_path / "trials.jsonl")
    assert second.saved(tmp_path / "trials.jsonl") == {}


def test_the_server_may_grow_once_at_its_first_load(tmp_path, few, monkeypatch):
    """28 December on the DGX: 172,920 MiB, then 173,532. That was our own vLLM, and the run paused before every first trial."""
    path, measure, memory = tmp_path / "trials.jsonl", second.measure, iter((173_532, 173_532, 174_144))
    few["gpu"] = (172_920, 0)

    async def grows(*trial):
        few["gpu"] = (next(memory), 0)
        return await measure(*trial)
    monkeypatch.setattr(second, "measure", grows)
    with pytest.raises(SystemExit, match="PAUSED before trial 3 of 3"):  # a second step is not ours
        collect(path)
    assert len(second.saved(path)) == 2


@pytest.mark.parametrize("fault", ["500", "disconnect"])
def test_a_failed_request_makes_the_run_invalid_for_good(tmp_path, few, fault):
    path = tmp_path / "trials.jsonl"

    async def run():
        async with serve(app(fault_for_prompt=lambda prompt: fault)) as base:
            await second.collect(path, base, "mock", None, 477_504)
    with pytest.raises(SystemExit, match="INVALID"):
        asyncio.run(run())
    with pytest.raises(SystemExit, match="INVALID"):
        second.load(path)


def test_the_command_continues_only_when_told_to_and_scores_only_a_complete_run(tmp_path, few):
    log = tmp_path / "vllm.log"
    log.write_text("GPU KV cache size: 477,504 tokens\n")
    (tmp_path / "trials.jsonl").write_text("")
    command = ["--base", "http://127.0.0.1:1", "--model", "m", "--pid", "1", "--vllm-log", str(log), "--out", str(tmp_path)]
    with pytest.raises(SystemExit) as error:
        second.main(command)
    assert error.value.code == 2
    with pytest.raises(SystemExit, match="3 trials are missing"):
        second.main(["--score", str(tmp_path)])
    assert not (tmp_path / "result.json").exists() and not (tmp_path / "verdict.json").exists()


@pytest.fixture(scope="module")
def simulated():
    return second.simulated(3, 0.15)


def test_the_scorer_reads_back_what_the_runner_writes(tmp_path, simulated):
    with (tmp_path / "trials.jsonl").open("w") as file:
        for case, subset, repeat in second.trials():
            p95, log, _ = simulated[case.name]
            file.write(json.dumps({"key": second.key(case, subset, repeat), "pid": 1, "kv_tokens": 477_504, "failed": 0,
                                   "ttft": [p95[frozenset(subset)]], "log": [vars(r) for r in log]}) + "\n")
    measured = second.load(tmp_path / "trials.jsonl")
    assert measured["flood 0"][2] == Engine(max_num_seqs=512, kv_tokens=477_504)
    result = second.judge(measured)
    assert result == second.judge(simulated)
    assert result["f3_v4"]["verdict"] == result["shared_blame"]["verdict"] == "PASS"


def test_an_f3_that_always_blames_one_team_fails(simulated, monkeypatch):
    real = second.ask
    monkeypatch.setattr(second, "ask", lambda *a: {**real(*a), "answer": "CSE"})
    result = second.judge(simulated)
    assert result["f3_v4"]["verdict"] == "FAIL" and "calm 0" in result["innocent_team_blamed_by_v4"]
    assert result["shared_blame"]["verdict"] == "INCONCLUSIVE"


def test_shared_blame_must_beat_the_simple_rules(simulated, monkeypatch):
    monkeypatch.setattr(second, "named", lambda victim, found: ("CSE", "OPS"))
    assert second.judge(simulated)["shared_blame"]["verdict"] == "FAIL"


def test_the_published_cases_are_the_ones_that_run():
    listed = re.findall(r"^\| ((?:flood|long|slots|self|four|calm|pause|shared|random)[^|]*?) \| (.*?) \| [A-Z_]+ \| [A-Z_, ]+ \|$", PLAN.read_text(encoding="utf-8"), re.M)
    cases = second.clear_cases() + second.open_cases()
    assert listed == [(c.name, " | ".join(f"{b.rate}/s × {b.words} → {b.output}" if (b := c.loads.get(t)) else "" for t in ("AIML", "CSE", "OPS", "MECH")))
                      for c in cases]
    assert len(second.trials()) == len({second.key(*t) for t in second.trials()}) == 621
