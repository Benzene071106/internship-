import json
from types import SimpleNamespace

import pytest

from enginesim import Engine
from live.signals import model_callbacks
from scripts import f3_cases
from twinloop.f3_incident import Logged, decide, explain, main

TARGETS = {"A": 3.0, "B": 3.0, "C": 3.0}
ENGINE = Engine(max_num_seqs=512, kv_tokens=477_504)


def load(tenant, rate, prompt=286, output=128, start=0.0, ttft=None):
    return [Logged(tenant, start + i / rate, prompt, output, ttft) for i in range(2 * rate)]


def test_names_the_tenant_with_few_long_prompts_over_the_one_with_most_requests():
    rows = load("A", 20) + load("B", 30, 3000, 32) + load("C", 100, 46, 8)
    out = explain(rows, TARGETS, ENGINE)["victims"]["A"]
    assert out["answer"] == "B"
    assert out["own_s"] + sum(out["rise_s"].values()) == pytest.approx(out["modeled_ttft_p95_s"])


def test_own_load_calm_and_unexplained_slowness():
    assert explain(load("A", 250) + load("B", 5), TARGETS, ENGINE)["victims"]["A"]["answer"] == "SELF"
    assert explain(load("A", 10) + load("B", 5), TARGETS, ENGINE)["victims"]["A"]["answer"] == "OK"
    slow = explain(load("A", 10, ttft=9.0) + load("B", 5, ttft=0.1), TARGETS, ENGINE)["victims"]
    assert (slow["A"]["answer"], slow["B"]["answer"]) == ("NON_LOAD", "OK")


def test_close_parts_are_unsure_and_one_tenant_can_only_blame_itself():
    assert decide({"A": 0.1, "B": 5.0, "C": 4.9}, "A") == "UNSURE"
    assert explain(load("A", 250), TARGETS, ENGINE)["victims"]["A"]["answer"] == "SELF"


def test_bad_input_is_rejected():
    for rows, targets in (([], TARGETS), (load("Z", 5), TARGETS), (load("A", 5), {"A": 0.0})):
        with pytest.raises(ValueError):
            explain(rows, targets, ENGINE)


def test_command_reads_a_gateway_log(tmp_path, capsys):
    rows = [{"group": r.tenant, "ts_start": 1e9 + r.arrival, "prompt_tokens": r.prompt, "output_tokens": r.output,
             "ttft_s": 5.0, "status": "ok"} for r in load("A", 20) + load("B", 200)]
    rows.append({"group": "B", "ts_start": 1e9, "status": "rejected"})
    log = tmp_path / "gateway.jsonl"
    log.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    main([str(log), "--target", "A=3", "--target", "B=5", "--max-num-seqs", "512"])
    assert json.loads(capsys.readouterr().out)["victims"]["A"]["answer"] == "B"


def test_live_view_uses_v4_when_given_server_settings(tmp_path):
    path = tmp_path / "engine.json"
    path.write_text(json.dumps({"kv_tokens": 477504, "max_num_seqs": 512, "batch_tokens": 8192}), encoding="utf-8")
    slos = {"window_s": 10, "targets": {t: {"ttft_p95_s": 3.0} for t in TARGETS}}
    _, blame = model_callbacks(SimpleNamespace(f2_serving=None, f3_mechanism=None, f3_engine=path), slos)
    window = lambda rows: [(r.arrival, {"group": r.tenant, "prompt_tokens": r.prompt, "requested_output_tokens": r.output})
                           for r in rows]
    shares = blame(window(load("A", 20) + load("B", 300)), 10)
    assert sum(shares.values()) == pytest.approx(1) and set(shares) == {"A", "B"}
    assert blame(window(load("A", 5)), 10) is None


def test_scorer_follows_the_plan():
    measured = f3_cases.simulated(1, 0.1)
    result = f3_cases.judge(measured)
    assert result["scored"] >= f3_cases.MIN_CASES and result["right"]["f3"] > result["right"]["most_requests"]
    blind = {name: {**m, "log": [Logged(r.tenant, r.arrival, r.prompt, r.output, 0.1) for r in m["log"]]}
             for name, m in measured.items()}
    assert f3_cases.judge(blind)["verdict"] == "FAIL"


def test_cases_have_no_name_pattern_and_enough_answers():
    culprits = [max((t for t in c.loads if t != f3_cases.VICTIM and not c.loads[t].start), key=lambda t: c.loads[t].rate
                    * (c.loads[t].words + c.loads[t].output)) for c in f3_cases.cases() if c.name.split("-")[0] in ("flood", "long", "slots", "mixed")]
    assert culprits.count("CSE") == culprits.count("OPS") == 8
    assert len({c.name for c in f3_cases.cases()}) == 28


def test_harness_runs_through_the_gateway_on_the_cpu_mock(tmp_path, monkeypatch):
    import asyncio
    few = [c for c in f3_cases.cases() if c.name in ("calm-5", "pause-5")]
    monkeypatch.setattr(f3_cases, "cases", lambda: few)
    asyncio.run(f3_cases.run(tmp_path / "out", None, None, None, 1))
    data = f3_cases.load(tmp_path / "out" / "f3_cases.jsonl", repeats=1)
    assert len(data["calm-5"]["p95"]) == 4 and data["calm-5"]["log"][0].ttft > 0
    with pytest.raises(ValueError, match="incomplete"):
        f3_cases.load(tmp_path / "out" / "f3_cases.jsonl", repeats=2)


@pytest.mark.parametrize("fault", ["500", "disconnect"])
def test_harness_stops_at_the_first_failed_request(tmp_path, monkeypatch, fault):
    import asyncio
    from contextlib import asynccontextmanager
    from scripts import fairness
    from stress.mock_vllm import app, serve

    @asynccontextmanager
    async def broken(_):
        async with serve(app(fault_for_prompt=lambda prompt: fault)) as backend:
            yield backend

    monkeypatch.setattr(fairness, "backend_for", broken)
    with pytest.raises(SystemExit, match="requests failed"):
        asyncio.run(f3_cases.run(tmp_path / "out", None, None, None, 1))
    assert len((tmp_path / "out" / "f3_cases.jsonl").read_text().splitlines()) == 1


def test_console_example_is_a_recorded_trial():
    from console.server import blame_example
    out = blame_example()
    assert out["source"] == "recorded" and out["victims"]["AIML"]["answer"] == "CSE"
