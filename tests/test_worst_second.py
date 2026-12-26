"""The second worst case on a simulated night."""
import json
import random

import pytest

from enginesim import Engine, Request, simulate
from enginesim.core import Trace
from stress import worst_case as worst, worst_second as second
from twinloop.f3_loop import Timed

KV = 443_536
QUIET, CREEP, HANG, CRASH, SUDDEN = 300.0, 600.0, 1080.0, 1380.0, 2700.0
END = SUDDEN + 300 + 600


def part(start, stop, name=None, flood=None, spread=0, pause=0, speed=1.0):
    engine, rng, requests, trace = Engine(kv_tokens=KV), random.Random(3), [], Trace()
    for tenant in worst.TENANTS:
        now = 0.0
        while (now := now + rng.expovariate(1)) < stop - start:
            requests.append(Request(now, *worst.CHAT, tenant))
    culprit = worst.CULPRITS.get(name)
    if flood:
        level = worst.clients(flood, KV)
        requests += [Request(spread * i / level, *flood[0], culprit) for i in range(level)]

    def again(result):
        at = result.finish + (rng.expovariate(1 / pause) if pause else 0)
        return Request(at, *flood[0], culprit) if result.request.tenant == culprit and at < stop - start else None
    done = simulate(requests, engine, on_finish=again if flood else None, trace=trace)
    rows = [Timed(r.request.tenant, start + r.request.arrival, r.request.prompt, r.request.output, r.ttft, start + r.finish) for r in done]
    used = [(start + step[0], step[6] / (KV // engine.block)) for step in trace.steps]
    # A real client notes each reading some milliseconds late: that is the fault that F4 v6 repairs.
    return rows, [(t + rng.uniform(0.0005, 0.01), next((k for at, k in reversed(used) if at <= t), 0.0)) for t in range(int(start), int(stop), 5)]


@pytest.fixture(scope="module")
def judged():
    with pytest.MonkeyPatch.context() as patch:
        for name, value in second.SETTINGS.items():
            patch.setattr(worst, name, value)
        rows, kv = part(QUIET, CREEP)
        more, used = part(CREEP, HANG, "creeping-overload", worst.CREEP, worst.CREEP_S, second.PAUSE_S)
        last, _ = part(SUDDEN, SUDDEN + 300, "sudden-flood", worst.SUDDEN)
        marks = {"quiet": {"start": QUIET, "end": CREEP},
                 "creeping-overload": {"start": CREEP, "end": HANG, "shape": worst.CREEP[0], "clients": worst.clients(worst.CREEP, KV)},
                 "hang-in-overload": {"start": HANG, "end": HANG + 180}, "crash-in-overload": {"start": CRASH, "end": CRASH + 720},
                 "sudden-flood": {"start": SUDDEN, "end": SUDDEN + 300, "shape": worst.SUDDEN[0], "clients": worst.clients(worst.SUDDEN, KV)}}
        result = {"scale": 1, "rehearsal": False, "kv_tokens": KV, "marks": marks,
                  "lane": {"events": [{"start": QUIET}, {"end": SUDDEN + 300}], "warm_up": {"requests": 600, "ok": 600}},
                  "outcomes": [(t, worst.TENANTS[0], 200) for t in range(0, int(END), 2)]}
        pages = [("GatewayTTFTSlow", CREEP + 400, SUDDEN - 100), ("VLLMStalled", HANG + 90, SUDDEN - 200),
                 ("GatewayTTFTSlow", SUDDEN + 200, END - 200)]
        yield worst.judge(result, rows + more + last, pages, kv + used, {"verdict": "PASS"})


def test_only_f3_is_expected_to_fail(judged):
    """docs/evidence/worst_second_prereg.md says so in advance. If F3 gets better, change both."""
    assert [name for name, ok in judged["parts"].items() if not ok] == ["F3"], json.dumps(judged, indent=1)
    assert set(judged["F3"]["answers"]["creeping-overload"].values()) == {"UNSURE"}
    assert set(judged["F3"]["answers"]["sudden-flood"].values()) == {"reports"}
    assert judged["F4"]["warned_after_s"] <= judged["F4 v3"]["warned_after_s"]
