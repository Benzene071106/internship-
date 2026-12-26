from dataclasses import replace
from random import Random

import pytest

from enginesim import Engine, Request, simulate
from scripts import f3_clients_cases as cases
from scripts import f3_second
from twinloop import f3_clients, f3_loop
from twinloop.f3_clients import chains, find_clients
from twinloop.f3_loop import Timed

TARGETS = dict.fromkeys(("A", "B", "F"), 3.0)


def timed(results):
    return sorted((Timed(x.request.tenant, x.request.arrival, x.request.prompt, x.request.output, x.ttft, x.finish) for x in results),
                  key=lambda r: r.arrival)


@pytest.fixture(scope="module")
def readers():
    """600 clients that read for 5 s before they ask again, and a team with steady traffic."""
    r, requests = Random(4), [Request(i * 60 / 600, 1024, 448, "F") for i in range(600)]
    at = 0.0
    while (at := at + r.expovariate(2)) < 240:
        requests.append(Request(at, 512, 128, "A"))
    return timed(simulate(requests, on_finish=lambda x: replace(x.request, arrival=x.finish + r.expovariate(1 / 5))
                          if x.request.tenant == "F" and x.finish < 235 else None))


def test_the_number_of_pausing_clients_is_found(readers):
    team = [r for r in readers if r.tenant == "F"]
    assert not f3_loop.waits_for_answers(team)
    found = find_clients(team)
    assert 550 <= found.count <= 700 and 40 <= found.ramp_s <= 80


def test_a_steady_team_and_a_short_log_are_not_clients(readers):
    assert find_clients([r for r in readers if r.tenant == "A"]) is None
    assert find_clients([r for r in readers if r.tenant == "F" and r.arrival < 15]) is None


def test_the_answer_names_the_flood_and_the_speed_of_the_server(readers):
    slower = Engine()
    slower = replace(slower, **{n: getattr(slower, n) / 1.12 for n in f3_clients.CONSTANTS})  # F3 believes in a faster server
    out = f3_clients.explain(readers, TARGETS, slower, start=150, draws=5)
    assert out["victims"]["A"]["answer"] == "F" and out["clients"]["F"] > 500
    assert 1.04 <= out["server_time_factor"] <= 1.2


def test_chains_keep_every_request_and_never_ask_before_the_answer(readers):
    team = [r for r in readers if r.tenant == "F"]
    for clients in (None, find_clients(team)):
        out = chains(team, clients, 1)
        assert sorted(r.arrival for chain in out for r, _ in chain) == [r.arrival for r in team]
        assert all(pause >= 0 and later.arrival >= earlier.finish for chain in out for (earlier, _), (later, pause) in zip(chain, chain[1:]))
    assert sorted(p for c in chains(team, None, 1) for _, p in c) == sorted(p for c in f3_loop.chains(team) for _, p in c)


def test_a_sick_server_is_not_blamed_on_a_team():
    r, rows = Random(5), []
    for team in "AB":
        at = 0.0
        while (at := at + r.expovariate(1)) < 120:
            rows.append(Timed(team, at, 256, 64, 8.0, at + 10))
    out = f3_clients.explain(rows, TARGETS, draws=5)
    assert {v["answer"] for v in out["victims"].values()} == {"NON_LOAD"}


def test_a_short_burst_and_one_team_alone_still_work():
    log = f3_second.simulated(0, 0.0)["flood 1"][1]
    targets = dict.fromkeys(("AIML", "CSE", "OPS"), 3.0)
    rows = [Timed(**vars(r), finish=r.arrival + r.ttft + 1) for r in log]
    assert f3_clients.explain(rows, targets, f3_second.SERVER, draws=5)["victims"]["AIML"]["answer"] == "CSE"
    alone = f3_clients.explain([r for r in rows if r.tenant == "CSE"], targets, f3_second.SERVER, draws=5)["victims"]
    assert alone["CSE"]["answer"] == "SELF"
    with pytest.raises(ValueError, match="target"):
        f3_clients.explain(rows, {"AIML": 3.0})
    with pytest.raises(ValueError, match="tenants"):
        f3_clients.explain(rows, targets, start=1e9)


def test_the_judge_uses_new_seeds_and_every_kind_of_incident():
    assert not set(cases.TUNE) & set(cases.JUDGE)
    kinds = {plan["kind"] for seed in cases.JUDGE for plan in cases.incident(seed)[1].values()}
    assert kinds == {"steady", "changing", "waiting", "pausing"}
    row = cases.one(50_078)
    assert row["truth"] == "CSE" == row["v6"]
    assert cases.summary([row])["v6"]["right"] == 1
