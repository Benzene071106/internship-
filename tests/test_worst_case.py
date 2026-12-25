"""The scorer of the worst-case test on a simulated night. The measuring part is rehearsed with --rehearse."""
from copy import deepcopy
import json
import random

import pytest

from enginesim import Engine, Request, simulate
from enginesim.core import Trace
from stress import worst_case as worst
from twinloop.f3_loop import Timed

KV = 443_536
QUIET, CREEP, HANG, CRASH, SUDDEN = 300.0, 540.0, 1020.0, 1320.0, 2640.0
END = SUDDEN + 300 + 600


def server(start, stop, flood, name, spread):
    """Both ordinary teams, and a flood of clients that join over `spread` seconds from `start`."""
    engine, rng, requests, trace = Engine(kv_tokens=KV), random.Random(3), [], Trace()
    shape, level = flood[0], worst.clients(flood, KV)
    for tenant in worst.TENANTS:
        now = 0.0
        while (now := now + rng.expovariate(1)) < stop - start:
            requests.append(Request(now, *worst.CHAT, tenant))
    requests += [Request(spread * i / level, *shape, worst.CULPRITS[name]) for i in range(level)]

    def again(result):
        old = result.request
        return Request(result.finish, *shape, old.tenant) if old.tenant == worst.CULPRITS[name] and result.finish < stop - start else None
    done = simulate(requests, engine, on_finish=again, trace=trace)
    rows = [Timed(r.request.tenant, start + r.request.arrival, r.request.prompt, r.request.output, r.ttft, start + r.finish) for r in done]
    used = [(start + step[0], step[6] / (KV // engine.block)) for step in trace.steps]
    return rows, [(t, next((k for at, k in reversed(used) if at <= t), 0.0))
                  for t in range(int(start), int(stop), 5)]


@pytest.fixture(scope="module")
def night():
    rng, rows = random.Random(5), []
    for tenant in worst.TENANTS:
        now = QUIET
        while (now := now + rng.expovariate(1)) < CREEP:
            rows.append(Timed(tenant, now, *worst.CHAT, 0.12 + 0.1 * rng.random(), now + 3))
    kv = [(t, 0.01) for t in range(0, int(CREEP), 5)]
    more, used = server(CREEP, HANG, worst.CREEP, "creeping-overload", worst.CREEP_S)
    last, _ = server(SUDDEN, SUDDEN + 300, worst.SUDDEN, "sudden-flood", 0)
    marks = {"quiet": {"start": QUIET, "end": CREEP},
             "creeping-overload": {"start": CREEP, "end": HANG, "shape": worst.CREEP[0], "clients": worst.clients(worst.CREEP, KV)},
             "hang-in-overload": {"start": HANG, "end": HANG + 180}, "crash-in-overload": {"start": CRASH, "end": CRASH + 720},
             "sudden-flood": {"start": SUDDEN, "end": SUDDEN + 300, "shape": worst.SUDDEN[0], "clients": worst.clients(worst.SUDDEN, KV)}}
    lane = {"events": [{"start": QUIET}, {"end": SUDDEN + 300}], "warm_up": {"requests": 600, "ok": 600}}
    result = {"scale": 1, "rehearsal": False, "kv_tokens": KV, "marks": marks, "lane": lane,
              "outcomes": [(t, worst.TENANTS[0], 200) for t in range(0, int(END), 2)]}
    pages = [("GatewayTTFTSlow", CREEP + 400, SUDDEN - 100), ("VLLMStalled", HANG + 90, SUDDEN - 200), ("GatewayTTFTSlow", SUDDEN + 200, END - 200)]
    return result, rows + more + last, pages, kv + used


@pytest.fixture(scope="module")
def judged(night):
    return worst.judge(*night, {"verdict": "PASS"})


def failed(found):
    return [name for name, ok in found["parts"].items() if not ok]


def test_a_simulated_night_fails_only_where_f3_is_known_to_be_weak(judged):
    """docs/evidence/worst_case_prereg.md says so in advance. If F3 gets better, change both."""
    assert failed(judged) == ["F3"], json.dumps(judged, indent=1)
    assert set(judged["F3"]["creeping-overload"].values()) == {"UNSURE", False}
    assert judged["F3"]["sudden-flood"] == {**dict.fromkeys(worst.TENANTS, "evals"), "ok": True}
    assert judged["F3 v5"]["verdict"] == "PASS"
    assert judged["F4"]["warned_after_s"] < judged["F4"]["slow_after_s"]


@pytest.mark.parametrize("part", ["service", "alerts", "F4", "Gateway under attack"])
def test_each_part_can_fail(night, part, monkeypatch):
    monkeypatch.setattr(worst, "explain", lambda *_: {"victims": {}})  # Slow, and not the question here.
    result, rows, pages, kv = deepcopy(night)
    attack = {"verdict": "PASS"}
    if part == "service":
        result["outcomes"] = [(t, who, 502 if t > END - 250 else ok) for t, who, ok in result["outcomes"]]
    elif part == "alerts":
        pages.append(("GatewayDown", QUIET + 10, QUIET + 60))
    elif part == "F4":
        kv = [(t, 0.01) for t, _ in kv]
    else:
        attack = {"verdict": "FAIL"}
    found = worst.judge(result, rows, pages, kv, attack)
    assert found["verdict"] == "FAIL" and sorted(failed(found)) == sorted(["F3", part])


def test_a_rehearsal_is_never_scored(night, monkeypatch):
    monkeypatch.setattr(worst, "explain", lambda *_: {"victims": {}})
    result = {**night[0], "rehearsal": True}
    assert worst.judge(result, *night[1:])["verdict"] == "NOT SCORED"


def test_an_incident_ends_when_it_is_resolved(tmp_path):
    def line(tag, at, alert="VLLMStalled", severity="page", number=1):
        return json.dumps({"subject": f"[{tag}] x", "notified_at": at, "incident": {"id": number, "alertname": alert, "severity": severity}})
    (tmp_path / "n").write_text("\n".join((line("INCIDENT OPEN", 5), line("INCIDENT STILL OPEN", 50), line("RESOLVED", 90),
                                           line("INCIDENT OPEN", 7, "GatewayDown", number=2), line("INCIDENT OPEN", 8, "Disk", "ticket", 3))))
    assert worst.spans(tmp_path / "n") == [("VLLMStalled", 5, 90), ("GatewayDown", 7, float("inf"))]


def test_f4_gets_its_events_under_its_own_names(night):
    marks = night[0]["marks"]
    events = worst.f4_events(marks, SUDDEN + 300, 1)
    assert [event["kind"] for event in events] == ["calm", "slow rise", "stall", "calm", "flood", "calm"]
    assert all(event["start"] < event["end"] for event in events)
    assert all(before["end"] <= after["start"] for before, after in zip(events, events[1:]))
    assert [event["end"] - event["start"] for event in events if event["kind"] == "calm"][-1] == 540
