import heapq
import math

import pytest

from enginesim import Engine, Request, simulate
from gateway.rates import Rates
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


# --- clients that try again, and per-minute limits

def client(**changes):
    return Team(prompt=286, output=128, rate_per_s=1.0, **changes)


def by_hand(rows, limit, teams, engine=SERVER):
    """The rules of the Gateway one attempt after the other, on a server that is always free: service takes the same time."""
    alone = simulate([Request(0.0, 286, 128)], engine)[0].finish
    rates = Rates({n: t.tokens_per_minute for n, t in teams.items() if t.tokens_per_minute},
                  {n: t.requests_per_minute for n, t in teams.items() if t.requests_per_minute}, 0.0)
    attempts, busy, served = [(at, i, 0) for i, (at, *_) in enumerate(rows)], [], {}
    while attempts:
        now, i, tries = heapq.heappop(attempts)
        busy = [end for end in busy if end > now]
        wait = None if len(busy) >= limit else rates.admit("burst", 414, now)
        if wait == 0:
            busy.append(now + alone)
            served[i] = now
        elif tries < teams["burst"].retries:
            heapq.heappush(attempts, (now + max(teams["burst"].retry_s, wait or 0), i, tries + 1))
    return served


@pytest.mark.parametrize("queue", [None, (10 ** 9, {})])
@pytest.mark.parametrize("limit, changes", [
    (1, {"retries": 3, "retry_s": 0.7}), (2, {"retries": 50, "retry_s": 1.3}), (100, {"requests_per_minute": 6}),
    (100, {"tokens_per_minute": 2000, "retries": 5, "retry_s": 2.0}), (1, {"requests_per_minute": 8, "retries": 9, "retry_s": 0.9})])
def test_who_gets_in_is_what_the_gateways_rules_say(limit, changes, queue):
    """Few requests, so that the server is never the bottleneck and the expectation can be worked out one by one."""
    rows = [(i * 1.7, 286, 128, "burst") for i in range(25)]
    teams = {"burst": client(**changes)}
    done = dispatch(rows, Policy("x", {"burst": limit}, queue), SERVER, teams)
    expected = by_hand(rows, limit, teams)
    assert {i for i, (_, r) in enumerate(done) if r} == set(expected)
    assert all(r.first_token > expected[i] for i, (_, r) in enumerate(done) if r)
    assert 0 < len(expected)


def test_trying_again_gets_more_through_but_the_wait_counts_from_the_first_try():
    policy, once, often = Policy(group_limits={"burst": 16}), {"burst": client()}, {"burst": client(retries=100, retry_s=1.0)}
    first, again = (dispatch(QUIET + BURST, policy, SERVER, teams) for teams in (once, often))
    share = lambda done: sum(1 for row, r in done if row[3] == "burst" and r)  # noqa: E731
    wait = lambda done: max(r.first_token - row[0] for row, r in done if row[3] == "burst" and r)  # noqa: E731
    assert share(again) > 2 * share(first) and wait(again) > 5 * wait(first)


def test_the_studio_reads_retries_and_per_minute_limits():
    teams = {"A": Team(prompt=512, output=128, rate_per_s=4.0, ttft_p95_s=5.0, requests_per_minute=60)}
    found = evaluate(teams, Policy())["teams"]["A"]["served"]
    assert found["point"] == pytest.approx(1.25 * 60 / 240, abs=0.03)  # a full minute at the start, then one per second


def test_the_slots_of_a_fair_queue_survive_a_round_trip():
    settings = {"group_limits": {}, "fair_queue": {"max_pending_tokens": 24576, "weights": {"a": 2}, "slots": 512}}
    assert Policy.from_settings("x", settings).settings() == settings
