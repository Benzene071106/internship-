from random import Random

import pytest

from enginesim import Engine, Request, simulate
from twinloop import f3_clients, f3_crowds
from twinloop.f3_loop import Timed

ENGINE = Engine(kv_tokens=443_536)


def night(seed, clients=520, grow=300, pause=5):
    """Two ordinary teams from 0 to 780 s, and from 300 s on a crowd that grows slowly and pauses after each answer."""
    r, requests = Random(seed), []
    for team in ("A", "B"):
        at = 0.0
        while (at := at + r.expovariate(1)) < 780:
            requests.append(Request(at, 768, 96, team))
    requests += [Request(300 + i * grow / clients, 640, 512, "F") for i in range(clients)]

    def again(x):
        at = x.finish + r.expovariate(1 / pause)
        return Request(at, 640, 512, "F") if x.request.tenant == "F" and at < 780 else None
    return sorted((Timed(x.request.tenant, x.request.arrival, x.request.prompt, x.request.output, x.ttft, x.finish)
                   for x in simulate(requests, ENGINE, on_finish=again)), key=lambda x: x.arrival)


@pytest.fixture(scope="module")
def slow():
    return night(0)


def test_a_crowd_that_grows_slowly_is_found_and_blamed(slow):
    own = [r for r in slow if r.tenant == "F"]
    assert f3_clients.find_clients(own) is None
    crowd = f3_crowds.find_crowd(own)
    assert crowd.count == pytest.approx(520, rel=0.05) and crowd.ramp_s == pytest.approx(300, rel=0.05)
    found = f3_crowds.explain(slow, dict.fromkeys("ABF", 3.0), ENGINE, 300.0)
    assert found["method"] == "f3-v7" and [found["victims"][t]["answer"] for t in "AB"] == ["F", "F"]


@pytest.mark.parametrize("clients, grow, pause", [(520, 400, 5), (700, 300, 10), (520, 30, 15), (400, 200, 5)])
def test_other_crowds(clients, grow, pause):
    crowd = f3_crowds.find_crowd([r for r in night(1, clients, grow, pause) if r.tenant == "F"])
    assert crowd.count == pytest.approx(clients, rel=0.1)


def test_streams_are_not_crowds():
    for seed in range(20):
        r, at, rows = Random(seed), 0.0, []
        steps = [(r.uniform(0, 300), r.uniform(0.3, 6)) for _ in range(3)]
        while (at := at + r.expovariate(next((rate for until, rate in sorted(steps) if at < until), 2))) < 300:
            rows.append(Timed("A", at, 100, 100, 0.1, at + r.uniform(3, 6)))
        assert f3_crowds.find_crowd(rows) is None, seed


def test_every_answer_brings_one_client_back():
    back = f3_crowds.returning([0.5, 3.2, 3.9], 400, 7.0)
    assert sum(back) == pytest.approx(3) and back[0] == pytest.approx(0.069, abs=0.001)


def test_too_little_to_see():
    assert f3_crowds.find_crowd([Timed("A", float(i), 9, 9, 0.1, i + 1.0) for i in range(29)]) is None


def test_without_a_new_find_the_answer_is_that_of_v6(slow):
    calm = [r for r in slow if r.arrival < 300]
    targets = dict.fromkeys("AB", 3.0)
    assert f3_crowds.explain(calm, targets, ENGINE) == f3_clients.explain(calm, targets, ENGINE) | {"method": "f3-v7"}
