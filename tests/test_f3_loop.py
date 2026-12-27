from dataclasses import replace
import json
from random import Random

import pytest

from enginesim import Engine, Request, simulate
from scripts import f3_second
from scripts.f3_loop_cases import JUDGE, TUNE, summary
from twinloop import f3_incident, f3_loop
from twinloop.f3_loop import Timed, chains, waits_for_answers

TARGETS = dict.fromkeys("ABF", 3.0)


@pytest.fixture(scope="module")
def flood():
    """Two small teams, and 377 clients that ask again as soon as they are answered: 1.25 times the KV cache."""
    r, requests = Random(1), [Request(i * 300 / 377, 1024, 448, "F") for i in range(377)]
    for team in "AB":
        at = 0.0
        while (at := at + r.expovariate(1)) < 480:
            requests.append(Request(at, 512, 128, team))
    results = simulate(requests, on_finish=lambda x: replace(x.request, arrival=x.finish + 0.002)
                       if x.request.tenant == "F" and x.finish < 480 else None)
    return [Timed(x.request.tenant, x.request.arrival, x.request.prompt, x.request.output, x.ttft, x.finish) for x in results]


def test_a_long_flood_is_blamed_over_the_whole_incident_and_over_its_last_minutes(flood):
    assert f3_incident.explain(flood, TARGETS)["victims"]["A"]["answer"] == "UNSURE"
    last = [r for r in flood if r.arrival >= 300]
    assert f3_incident.explain(last, TARGETS)["victims"]["A"]["answer"] == "NON_LOAD"
    for start in (float("-inf"), 300):
        out = f3_loop.explain(flood, TARGETS, start=start)
        assert out["waits_for_answers"] == ["F"]
        assert out["victims"]["A"]["answer"] == out["victims"]["B"]["answer"] == "F"


def test_only_clients_that_wait_count_as_waiting(flood):
    teams = {t: [r for r in flood if r.tenant == t] for t in "ABF"}
    assert waits_for_answers(teams["F"]) and not waits_for_answers(teams["A"])
    r, at, rows = Random(2), 0.0, []
    while (at := at + r.expovariate(200)) < 30:  # so dense that every request comes just after some answer
        rows.append(Timed("X", at, 256, 128, 0.1, at + r.uniform(1, 3)))
    assert not waits_for_answers(rows)
    assert not waits_for_answers([replace(row, finish=None) for row in rows])


def test_chains_give_every_request_to_one_client():
    rows = [Timed("X", 0.0, 1, 1, finish=2.0), Timed("X", 0.5, 1, 1, finish=5.0), Timed("X", 2.1, 1, 1, finish=4.0), Timed("X", 4.1, 1, 1)]
    out = chains(rows)
    assert [[r.arrival for r, _ in c] for c in out] == [[0.0, 2.1, 4.1], [0.5]]
    assert [round(p, 3) for _, p in out[0]] == [0.0, 0.1, 0.1]


def test_short_bursts_get_exactly_the_answer_of_v4():
    for case in ("flood 0", "four teams 1", "pause 2", "random 9410"):
        log = f3_second.simulated(0, 0.0)[case][1]
        targets = dict.fromkeys({r.tenant for r in log}, 3.0)
        rows = [Timed(**vars(r), finish=r.arrival + r.ttft + r.output * 0.02) for r in log]
        assert f3_loop.explain(rows, targets)["victims"] == f3_incident.explain(log, targets)["victims"]


def test_the_log_reader_adds_the_end_of_each_answer(tmp_path):
    path = tmp_path / "gateway.jsonl"
    row = {"group": "A", "ts_start": 10.0, "prompt_tokens": 5, "output_tokens": 6, "ttft_s": 0.5, "e2e_s": 2.0, "status": "ok", "probe": "0"}
    path.write_text(json.dumps(row) + "\n" + json.dumps({**row, "status": "error"}) + "\n")
    assert f3_loop.read_log(path) == [Timed("A", 10.0, 5, 6, 0.5, 12.0)]


def test_bad_input_and_separate_seeds():
    with pytest.raises(ValueError, match="tenants"):
        f3_loop.explain([Timed("A", 0.0, 1, 1)], TARGETS, start=5.0)
    with pytest.raises(ValueError, match="target"):
        f3_loop.explain([Timed("Z", 0.0, 1, 1)], TARGETS)
    assert not set(TUNE) & set(JUDGE)
    assert summary([])["v5"]["right"] == 0


def test_engine_settings_reach_the_replay(flood):
    out = f3_loop.explain(flood, TARGETS, Engine(kv_tokens=4_000_000), draws=3)
    assert out["victims"]["A"]["modeled_ttft_p95_s"] < 3
