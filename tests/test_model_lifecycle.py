from dataclasses import replace
import json
import random

import pytest

from enginesim import Engine, Request, simulate
from twinloop.audit import SQLiteAuditStore
from twinloop.drift import DriftConfig, assess, load_drift_config
from twinloop.f3_incident import CONSTANTS
from twinloop.mechanism import Mechanism, MechanismMismatch
from twinloop.models import Models, faster_or_slower, refit
from twinloop.shadow import Served, read_served, segments, shadow

SERVING = {"gpu_name": "B200", "model": "m", "vllm_version": "0.11.1", "flags": {}, "max_num_batched_tokens": 8192,
           "max_model_len": 4096, "gpu_memory_utilization": 0.85}
CONFIG = DriftConfig()
SHORT = {"window_s": 20.0, "min_requests": 20}


def traffic(engine, rate=4.0, bursts=30, seed=1, prompt=600, output=80, noise=0.0):
    """What a real server with these constants would have logged: `bursts` busy spells with a pause between them."""
    rng, rows, start = random.Random(seed), [], 0.0
    for _ in range(bursts):
        now, requests = start, []
        for i in range(120):
            now += rng.expovariate(rate)
            requests.append(Request(now, prompt + rng.randrange(200), output, "AB"[i % 2]))
        for r in simulate(requests, engine):
            stretch = 1 + rng.uniform(-noise, noise)
            rows.append(Served(r.request.tenant, r.request.arrival, r.request.prompt, r.request.output, r.ttft * stretch, r.finish))
        start = max(r.finish for r in rows) + 5
    return rows


def pairs(rows, engine=Engine()):
    return shadow(rows, engine, **SHORT)


# --- shadow mode

def test_the_right_model_agrees_with_the_server():
    found = pairs(traffic(Engine(), bursts=4))
    assert len(found) >= 8
    assert all(abs(p["predicted"] / p["observed"] - 1) < 0.01 and p["inside"] for p in found)


def test_segments_are_cut_only_where_the_server_was_idle():
    rows = traffic(Engine(), bursts=3)
    cut = segments(rows)
    assert len(cut) >= 3 and sum(map(len, cut)) == len(rows)
    for before, after in zip(cut, cut[1:]):
        assert max(r.finish for r in before) < min(r.arrival for r in after)


@pytest.mark.parametrize("real", (0.9, 1.1))
def test_an_overloaded_server_is_not_judged(real):
    """Clients that wait for their answer ask less often when the server is slow. Replaying those arrivals on a model that
    is 10% slower or faster than the server builds or drains the queue at the wrong time, and a good model looks bad."""
    clients = [Request(i * 0.2, 1024, 448, "A") for i in range(380)]
    again = lambda r: replace(r.request, arrival=r.finish) if r.finish < 300 else None  # noqa: E731
    rows = [Served(r.request.tenant, r.request.arrival, 1024, 448, r.ttft, r.finish)
            for r in simulate(clients, faster_or_slower(Engine(), real), on_finish=again)]
    full = [p for p in pairs(rows) if p["start"] >= 60]
    assert sum(not p["inside"] for p in full) >= 4
    assert all("nearly full" in p["outside"] for p in full)


def test_a_model_that_is_far_too_slow_cannot_excuse_itself():
    rows = traffic(Engine(), bursts=4)
    assert all(p["outside"] is None for p in pairs(rows, faster_or_slower(Engine(), 5)))


def test_traffic_outside_the_measured_region_is_marked_and_not_scored():
    found = pairs(traffic(Engine(), bursts=2, output=20))
    assert found and all(p["outside"] for p in found)
    assert assess(found * 10, CONFIG)["state"] == "NOT_ENOUGH_DATA"


def test_a_log_is_read_without_probes_and_rejections(tmp_path):
    line = {"group": "A", "ts_start": 10.0, "prompt_tokens": 300, "output_tokens": 80, "ttft_s": 0.2, "e2e_s": 2.0,
            "status": "ok", "probe": "0"}
    log = tmp_path / "gateway.jsonl"
    lines = [line, {**line, "probe": "1"}, {**line, "status": "error", "ttft_s": None}, {**line, "ts_start": 9.0}]
    log.write_text("\n".join(map(json.dumps, lines)), encoding="utf-8")
    assert read_served([log]) == [Served("A", 9.0, 300, 80, 0.2, 11.0), Served("A", 10.0, 300, 80, 0.2, 12.0)]


def test_a_log_from_several_replicas_is_refused(tmp_path):
    line = {"group": "A", "ts_start": 10.0, "prompt_tokens": 300, "output_tokens": 80, "ttft_s": 0.2, "e2e_s": 2.0, "status": "ok"}
    log = tmp_path / "gateway.jsonl"
    log.write_text("\n".join(json.dumps({**line, "replica": r}) for r in "ab"), encoding="utf-8")
    with pytest.raises(ValueError, match="replica"):
        read_served([log])


# --- drift

def pair(predicted=1.0, observed=1.0, **changes):
    return {"start": 0.0, "team": "A", "predicted": predicted, "lower": predicted * .76, "upper": predicted * 1.77,
            "observed": observed, "inside": predicted * .76 <= observed <= predicted * 1.77, "outside": None, **changes}


def test_a_good_model_has_not_drifted():
    found = assess([pair()] * 40, CONFIG)
    assert found["state"] == "OK" and found["median_ape"] == 0 and found["coverage"] == 1


def test_drift_needs_several_bad_windows_in_a_row():
    good, bad = [pair()] * 40, pair(observed=3.0)
    states = [assess(good + [bad] * n, CONFIG)["state"] for n in range(30)]
    first = states.index("DRIFT")
    assert first >= CONFIG.consecutive
    assert states == ["OK"] * first + ["DRIFT"] * (30 - first)  # no flapping


def test_drift_ends_only_after_as_many_good_windows():
    history = [pair()] * 40 + [pair(observed=3.0)] * 30
    states = [assess(history + [pair()] * n, CONFIG)["state"] for n in range(40)]
    back = states.index("OK")
    assert back >= CONFIG.consecutive and set(states[back:]) == {"OK"}


def test_too_few_measurements_give_no_verdict():
    assert assess([pair(observed=9.0)] * (CONFIG.min_pairs - 1), CONFIG)["state"] == "NOT_ENOUGH_DATA"
    assert assess([], CONFIG)["state"] == "NOT_ENOUGH_DATA"


def test_more_load_is_not_drift_but_a_slower_server_is():
    calm = pairs(traffic(Engine(), bursts=12, noise=0.05))
    busy = pairs(traffic(Engine(), rate=9.0, bursts=12, seed=2, noise=0.05))
    slow = pairs(traffic(faster_or_slower(Engine(), 1.6), rate=9.0, bursts=12, seed=3, noise=0.05))
    assert assess(calm + busy, CONFIG)["state"] == "OK"
    assert assess(calm + slow, CONFIG)["state"] == "DRIFT"


def test_the_config_file_has_the_defaults():
    assert load_drift_config() == CONFIG


# --- models

@pytest.fixture
def models(tmp_path):
    return Models(SQLiteAuditStore(tmp_path / "audit.sqlite"), Mechanism.from_config(SERVING))


@pytest.fixture
def evidence(tmp_path):
    path = tmp_path / "result.md"
    path.write_text("4.2%", encoding="utf-8")
    return path


def test_a_model_cannot_be_used_before_someone_activates_it(models, evidence):
    version = models.register(Engine(), "asha", [evidence])
    assert models.active(SERVING) is None
    models.activate(version, "ravi")
    assert models.active(SERVING)["engine"] == Engine()


def test_a_first_model_needs_evidence(models):
    version = models.register(Engine(), "asha", [])
    with pytest.raises(ValueError, match="evidence"):
        models.activate(version, "ravi")


def test_changed_evidence_is_noticed(models, evidence):
    version = models.register(Engine(), "asha", [evidence])
    assert models.changed_evidence(version) == []
    evidence.write_text("99%", encoding="utf-8")
    assert models.changed_evidence(version) == [str(evidence)]
    with pytest.raises(ValueError, match="evidence"):
        models.activate(version, "ravi")


def test_the_same_constants_are_the_same_version(models, evidence):
    assert models.register(Engine(), "asha", [evidence]) == models.register(Engine(), "ravi", [evidence])
    assert models.register(replace(Engine(), step_s=0.02), "asha", []) != models.register(Engine(), "asha", [])


def test_another_server_setting_gets_no_answer(models, evidence):
    models.activate(models.register(Engine(), "asha", [evidence]), "ravi")
    with pytest.raises(MechanismMismatch, match="vllm_version"):
        models.active({**SERVING, "vllm_version": "0.12.0"})


def test_refit_shadow_promote_and_roll_back(models, evidence):
    old = models.register(Engine(), "asha", [evidence])
    models.activate(old, "ravi")
    rows = traffic(faster_or_slower(Engine(), 1.6), rate=3.0, bursts=30, noise=0.05)
    result = refit(models, rows, CONFIG, "asha", **SHORT)
    assert result["scale"] == pytest.approx(1.6, rel=0.05)
    assert result["better"] and result["new"]["median_ape"] < 0.1 < result["old"]["median_ape"]
    assert models.active(SERVING)["version"] == old  # nobody has approved it yet
    models.activate(result["version"], "ravi")
    assert models.active(SERVING)["version"] == result["version"]
    models.roll_back("ravi", "wrong day")
    assert models.active(SERVING)["version"] == old
    with pytest.raises(ValueError, match="earlier"):
        models.roll_back("ravi", "again")


def test_a_refit_that_is_not_better_cannot_be_promoted(models, evidence):
    models.activate(models.register(Engine(), "asha", [evidence]), "ravi")
    result = refit(models, traffic(Engine(), rate=3.0, noise=0.2), CONFIG, "asha", **SHORT)
    assert not result["better"]
    if result["version"] != models.active(SERVING)["version"]:
        with pytest.raises(ValueError, match="shadow"):
            models.activate(result["version"], "ravi")


def test_the_judging_half_is_never_used_for_fitting(models, evidence):
    """The server is slow in the first half only. A fit that saw the second half would not land on 1.6."""
    models.activate(models.register(Engine(), "asha", [evidence]), "ravi")
    first = traffic(faster_or_slower(Engine(), 1.6), rate=3.0, bursts=15)
    shift = max(r.finish for r in first) + 10
    second = [replace(r, arrival=r.arrival + shift, finish=r.finish + shift) for r in traffic(Engine(), rate=3.0, bursts=15, seed=5)]
    result = refit(models, first + second, CONFIG, "asha", **SHORT)
    assert result["scale"] == pytest.approx(1.6, rel=0.05)
    assert not result["better"]


def test_refit_with_too_little_data_registers_nothing(models, evidence):
    models.activate(models.register(Engine(), "asha", [evidence]), "ravi")
    with pytest.raises(ValueError, match="not enough"):
        refit(models, traffic(Engine(), bursts=2), CONFIG, "asha", **SHORT)
    assert len(models.all()) == 1


def test_scaling_changes_only_the_times():
    slow = faster_or_slower(Engine(), 2.0)
    assert all(getattr(slow, n) == 2 * getattr(Engine(), n) for n in CONSTANTS)
    assert (slow.kv_tokens, slow.max_num_seqs, slow.batch_tokens) == (Engine().kv_tokens, 2048, 8192)
