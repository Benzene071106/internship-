import json
from pathlib import Path
import statistics

import pytest

from enginesim import Engine
from scripts.twin_software_check import WRONG, check, lifecycle
from tests.test_model_lifecycle import SERVING, traffic
from tests.test_policy_changes import GATEWAY, SLOS
from twinloop.audit import SQLiteAuditStore
from twinloop.mechanism import Mechanism, MechanismMismatch
from twinloop.models import Models, faster_or_slower
from twinloop.policy_sim import Policy, Team
from twinloop.studio import compare_policies, load_scenario, model_status, resweep_proposal, watch
from twinloop.__main__ import main

ROOT = Path(__file__).resolve().parents[1]
TEAMS = {"a": Team(prompt=600, output=80, rate_per_s=1.0, ttft_p95_s=5.0)}
SHORT = {"window_s": 20.0, "min_requests": 20}


@pytest.fixture
def models(tmp_path):
    return Models(SQLiteAuditStore(tmp_path / "audit.sqlite"), Mechanism.from_config(SERVING))


@pytest.fixture
def active(models, tmp_path):
    (tmp_path / "result.md").write_text("4.2%", encoding="utf-8")
    models.activate(models.register(Engine(), "asha", [tmp_path / "result.md"]), "ravi")
    return models


def test_before_any_shadow_run_the_confidence_is_unknown(active):
    status = model_status(active, SERVING)
    assert status["state"] == "NOT_ENOUGH_DATA" and status["pairs"] == 0
    assert compare_policies(active, SERVING, TEAMS, [Policy()])["policies"][0]["verdict"] == "PASS (provisional)"


def test_shadow_results_become_the_confidence(active, tmp_path):
    status = watch(active, traffic(Engine(), rate=3.0, bursts=10), "asha", tmp_path, **SHORT)
    assert status["state"] == "OK" and status["coverage"] == 1 and status["proposal"] is None
    assert compare_policies(active, SERVING, TEAMS, [Policy()])["model"]["coverage"] == 1


def test_the_same_log_twice_counts_once(active, tmp_path):
    rows = traffic(Engine(), rate=3.0, bursts=10)
    once = watch(active, rows, "asha", tmp_path, **SHORT)["pairs_seen"]
    assert watch(active, rows, "asha", tmp_path, **SHORT)["pairs_seen"] == once


def test_a_drifted_model_answers_nothing_and_proposes_a_sweep(active, tmp_path):
    status = watch(active, traffic(faster_or_slower(Engine(), 1.8), rate=3.0, bursts=12), "asha", tmp_path, **SHORT)
    assert status["state"] == "DRIFT"
    report, = compare_policies(active, SERVING, TEAMS, [Policy()])["policies"]
    assert report["verdict"] == "UNKNOWN" and "drift" in report["reason"] and report["teams"] == {}
    text = (tmp_path / status["proposal"]).read_text(encoding="utf-8")
    assert text.startswith("# REQUIRES HUMAN APPROVAL")
    assert all(line.startswith("#") or not line for line in text.splitlines())  # nothing in it can be run as it is


def test_a_new_model_starts_with_a_clean_record(active, tmp_path):
    watch(active, traffic(faster_or_slower(Engine(), 1.8), rate=3.0, bursts=12), "asha", tmp_path, **SHORT)
    version = active.register(faster_or_slower(Engine(), 1.8), "asha")
    active.shadowed(version, active.in_use()["version"], {"scale": 1.8, "better": True, "old": {}, "new": {}}, "asha")
    active.activate(version, "ravi")
    assert model_status(active, SERVING)["state"] == "NOT_ENOUGH_DATA"


def test_another_server_gets_no_answer(active):
    with pytest.raises(MechanismMismatch):
        compare_policies(active, {**SERVING, "model": "other"}, TEAMS, [Policy()])


def test_the_sweep_is_around_the_knee():
    text = resweep_proposal(traffic(Engine(), bursts=1), Engine(), "median error 45%")
    levels = [int(n) for n in text.split("concurrency ")[1].split("\n")[0].split(",")]
    knee = Engine().kv_tokens / (700 + 80)
    assert levels == sorted(levels) and levels[0] == pytest.approx(0.75 * knee, rel=.05) and levels[-1] == pytest.approx(1.25 * knee, rel=.05)


# --- the command line

SCENARIO = """
teams:
  quiet: {prompt: 512, output: 128, rate_per_s: 2, ttft_p95_s: 5.0}
  CSE: {prompt: 1024, output: 256, rate_per_s: 12}
policies:
  cap 40: {group_limits: {CSE: 40}}
"""


@pytest.fixture
def folder(tmp_path, monkeypatch):
    (tmp_path / "slos.yaml").write_text(SLOS, encoding="utf-8")
    (tmp_path / "gateway.yaml").write_text(GATEWAY, encoding="utf-8")
    (tmp_path / "scenario.yaml").write_text(SCENARIO, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def run(capsys, *args):
    code = main(["--audit", "audit.sqlite", *args])
    return code, capsys.readouterr().out


def test_a_change_from_the_command_line(folder, capsys):
    code, out = run(capsys, "compare", "scenario.yaml", "--gateway", "gateway.yaml")
    assert code == 0 and "cap 40" in out and "today" in out and "MODELED" in out
    code, out = run(capsys, "change", "propose", "scenario.yaml", "cap 40", "--gateway", "gateway.yaml", "--by", "asha")
    assert code == 0 and "change 1" in out
    assert run(capsys, "change", "approve", "1", "--by", "asha")[0] == 1
    assert run(capsys, "change", "approve", "1", "--by", "ravi")[0] == 0
    code, out = run(capsys, "change", "apply", "1", "--gateway", "gateway.yaml", "--by", "ravi")
    assert code == 0 and "restart" not in out.lower() and "digest" in out
    assert "CSE: 40" in (folder / "gateway.yaml").read_text(encoding="utf-8")
    assert run(capsys, "change", "rollback", "1", "--gateway", "gateway.yaml", "--by", "ravi", "--reason", "slower")[0] == 0
    assert "CSE: 64" in (folder / "gateway.yaml").read_text(encoding="utf-8")
    code, out = run(capsys, "change", "list")
    assert "ROLLED_BACK" in out
    code, out = run(capsys, "history")
    assert [json.loads(line)["payload"]["action"] for line in out.splitlines()] == ["PROPOSED", "APPROVED", "APPLIED", "ROLLED_BACK"]


def test_a_fair_queue_still_needs_a_restart(folder, capsys):
    (folder / "scenario.yaml").write_text(SCENARIO + "  queue: {fair_queue: {max_pending_tokens: 50000}}\n", encoding="utf-8")
    assert run(capsys, "change", "propose", "scenario.yaml", "queue", "--gateway", "gateway.yaml", "--by", "asha")[0] == 0
    assert run(capsys, "change", "approve", "1", "--by", "ravi", "--reason", "trial")[0] == 0
    code, out = run(capsys, "change", "apply", "1", "--gateway", "gateway.yaml", "--by", "ravi")
    assert code == 0 and "Restart the Gateway" in out


def test_models_from_the_command_line(folder, capsys):
    (folder / "result.md").write_text("4.2%", encoding="utf-8")
    code, out = run(capsys, "model", "register", "--evidence", "result.md", "--by", "asha")
    version = out.split()[-1]
    assert code == 0 and run(capsys, "model", "activate", version, "--by", "ravi")[0] == 0
    log = folder / "gateway.jsonl"
    log.write_text("\n".join(json.dumps({"group": r.team, "ts_start": r.arrival, "prompt_tokens": r.prompt, "output_tokens": r.output,
                                         "ttft_s": r.ttft, "e2e_s": r.finish - r.arrival, "status": "ok"})
                             for r in traffic(faster_or_slower(Engine(), 1.6), rate=3.0)), encoding="utf-8")
    window = ("--window", "20", "--min-requests", "20")
    code, out = run(capsys, "shadow", str(log), *window, "--by", "asha")
    assert code == 3 and "DRIFT" in out  # a scheduled check can act on the exit status
    code, out = run(capsys, "model", "refit", str(log), *window, "--by", "asha")
    new = out.split("version ")[1].split()[0]
    assert code == 0 and run(capsys, "model", "activate", new, "--by", "ravi")[0] == 0
    code, out = run(capsys, "model", "list")
    assert f"* {new}" in out
    assert run(capsys, "model", "rollback", "--by", "ravi", "--reason", "test")[0] == 0


def test_a_mistake_is_one_line_and_not_a_traceback(folder, capsys):
    code = main(["--audit", "audit.sqlite", "compare", "missing.yaml"])
    assert code == 1 and "missing.yaml" in capsys.readouterr().err


@pytest.mark.parametrize("text", ["teams: 5", "teams: {}", "teams: {a: {prompt: 5}}", "[]", "teams: {a: {prompt: 600, output: 80, rate_per_s: 1}}\nmore: 1",
                                  "teams: {a: {prompt: 600, output: 80, rate_per_s: 1}}\npolicies: {x: {auth: off}}"])
def test_a_wrong_scenario_file_is_refused(tmp_path, text):
    (tmp_path / "s.yaml").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        load_scenario((tmp_path / "s.yaml").read_text(encoding="utf-8"))


def test_the_example_scenario_shows_a_trade_off():
    teams, policies = load_scenario((ROOT / "configs/scenarios/batch_flood.yaml").read_text(encoding="utf-8"))
    assert len(teams) == 2 and [p.name for p in policies] == ["cap 40", "cap 60"]


def test_everything_works_on_the_recorded_b200_logs():
    """MEASURED latencies of 18 December. The figures stand in docs/twin_lifecycle.md."""
    table = check()
    assert len(table) == 54
    assert max(abs(r["modeled_served"] - r["measured_served"]) for r in table) < 0.01
    median = {(key, p): statistics.median(r[key] for r in table if r["policy"] == p)
              for key in ("modeled_ttft_s", "measured_ttft_s") for p in ("no policy", "cap 16")}
    assert median["modeled_ttft_s", "cap 16"] < median["modeled_ttft_s", "no policy"]
    assert median["measured_ttft_s", "cap 16"] < median["measured_ttft_s", "no policy"]
    found = lifecycle()
    assert found["right"]["state"] == "OK"
    for scale in WRONG:
        assert found[scale]["state"] == "DRIFT"
        assert found[scale]["refit"]["better"] and found[scale]["refit"]["scale"] * scale == pytest.approx(1, abs=0.1)
