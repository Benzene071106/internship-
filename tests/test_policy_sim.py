import math

import pytest

from enginesim import Engine, Request, simulate
from scripts.fair_queue_sim import dispatch as reference
from twinloop.policy_sim import Policy, Team, compare, dispatch, evaluate

QUIET = [(i / 20, 286, 128, "quiet") for i in range(40)]
BURST = [(i / 300, 286, 128, "burst") for i in range(300)]
SERVER = Engine(max_num_seqs=512, kv_tokens=477_504)


def team(**changes):
    return Team(**{"prompt": 512, "output": 128, "rate_per_s": 1.0, "ttft_p95_s": 5.0, **changes})


def test_without_a_policy_it_is_the_plain_simulation():
    rows = sorted(QUIET + BURST)
    plain = simulate([Request(*row) for row in rows], SERVER)
    assert [done.first_token for _, done in dispatch(rows, Policy(), SERVER)] == [r.first_token for r in plain]


def test_the_limit_rejects_exactly_the_requests_that_find_it_full():
    limit = 16
    done = dispatch(QUIET + BURST, Policy(group_limits={"burst": limit}), SERVER)
    served = [(row[0], r.finish) for row, r in done if row[3] == "burst" and r]
    for row, r in done:
        if row[3] == "quiet":
            assert r
            continue
        busy = sum(start < row[0] < finish for start, finish in served)
        assert busy < limit if r else busy == limit


def test_fair_queue_matches_the_existing_simulation():
    expected = {(row[0], row[3]): first for row, _, first, _ in reference(QUIET + BURST, 16384)}
    done = dispatch(QUIET + BURST, Policy(fair_queue=(16384, {})), SERVER)
    assert {(row[0], row[3]): r.first_token for row, r in done} == expected


def test_the_limit_alone_and_behind_a_queue_that_never_waits_agree():
    limit = Policy(group_limits={"burst": 16})
    behind = Policy(group_limits={"burst": 16}, fair_queue=(10**9, {}))
    assert dispatch(QUIET + BURST, limit, SERVER) == dispatch(QUIET + BURST, behind, SERVER)


def test_a_limit_of_zero_serves_nothing_and_cannot_meet_a_target():
    report = evaluate({"a": team(), "b": team()}, Policy(group_limits={"b": 0}))
    assert report["teams"]["b"]["served"]["upper"] == 0
    assert report["teams"]["b"]["ttft"]["verdict"] == "RISKY"
    assert report["verdict"] == "RISKY"


def test_light_load_passes_only_provisionally():
    report = evaluate({"a": team(), "b": team(min_served=1.0)}, Policy())
    assert report["verdict"] == "PASS (provisional)"
    assert report["gpu_tested"] is False
    a = report["teams"]["a"]["ttft"]
    assert 0 < a["lower"] <= a["point"] <= a["upper"] <= 5.0


def test_outside_the_measured_region_there_is_no_number():
    for bad in (team(prompt=100), team(output=2000), team(rate_per_s=31)):
        report = evaluate({"a": team(), "b": bad}, Policy())
        assert report["verdict"] == "UNKNOWN" and report["teams"] == {}
        assert "b" in report["reason"] or "rate" in report["reason"]


def test_comparison_puts_the_policy_that_protects_the_quiet_team_first():
    teams = {"quiet": team(rate_per_s=2), "burst": team(prompt=1024, output=256, rate_per_s=12, ttft_p95_s=None)}
    found = compare(teams, [Policy("today"), Policy("cap", {"burst": 40})])
    assert [r["policy"]["name"] for r in found["policies"]] == ["cap", "today"]
    assert found["best"] == "cap"
    # The price is visible, and a promised share for the capped team turns the same policy down.
    assert found["policies"][0]["teams"]["burst"]["served"]["upper"] < 0.9
    teams["burst"] = teams["burst"].model_copy(update={"min_served": 0.9})
    again = compare(teams, [Policy("today"), Policy("cap", {"burst": 40})])
    assert again["best"] is None
    cap = next(r for r in again["policies"] if r["policy"]["name"] == "cap")
    assert cap["verdict"] == "RISKY" and "burst" in cap["reason"]


def test_a_queue_that_takes_too_long_to_simulate_gets_no_verdict(monkeypatch):
    monkeypatch.setattr("twinloop.policy_sim.MAX_REPLAYS", 1)
    monkeypatch.setattr("twinloop.policy_sim.replays", lambda jobs: [dispatch(*job) for job in jobs])
    report = evaluate({"a": team(rate_per_s=9.0)}, Policy("queue", {}, (1000, {})))
    assert report["verdict"] == "UNKNOWN" and "overload" in report["reason"] and report["teams"] == {}


def test_same_input_same_answer():
    teams = {"a": team(), "b": team(rate_per_s=3)}
    assert evaluate(teams, Policy()) == evaluate(teams, Policy())


def test_the_fair_queue_helps_the_quiet_team_and_rejects_nobody():
    def slowest(policy):
        done = dispatch(QUIET + BURST, policy, SERVER)
        assert all(result for _, result in done)
        return max(r.first_token - row[0] for row, r in done if row[3] == "quiet")
    assert slowest(Policy(fair_queue=(16384, {}))) < slowest(Policy()) / 2


def test_a_policy_with_a_queue_is_judged_like_any_other():
    teams = {"a": team(rate_per_s=0.3), "b": team(rate_per_s=0.3, min_served=1.0)}
    report = evaluate(teams, Policy("queue", {"b": 50}, (16384, {"a": 2})))
    assert report["verdict"] == "PASS (provisional)"
    assert report["policy"]["fair_queue"] == {"max_pending_tokens": 16384, "weights": {"a": 2}}


@pytest.mark.parametrize("bad", [{"rate_per_s": 0}, {"rate_per_s": math.inf}, {"prompt": 0}, {"prompt": 1.5},
                                 {"min_served": 1.1}, {"ttft_p95_s": -1}, {"surprise": 1}])
def test_a_wrong_scenario_is_refused(bad):
    with pytest.raises(ValueError):
        team(**bad)


@pytest.mark.parametrize("limits,queue", [({"a": -1}, None), ({"a": True}, None), ({}, (0, {})), ({}, (10, {"a": -1}))])
def test_a_wrong_policy_is_refused(limits, queue):
    with pytest.raises(ValueError):
        Policy("bad", limits, queue)
