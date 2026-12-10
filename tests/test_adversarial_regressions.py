"""Small deterministic reproductions found during the adversarial review."""
import asyncio
import json
import math

import pytest
from aiohttp import web

from replay import driver
from replay.plan import read_capacity, Arrival
from twinloop.drift import DriftConfig, DriftTracker, Observation
from test_replay import row, serve
from test_twinloop_recalibrate import fixture, approved, CONFIG, WINDOW, transitions


def test_capacity_rejects_invalid_reason_even_when_valid_true(tmp_path):
    path = tmp_path / "capacity.csv"
    path.write_text("prompt_len,max_tokens,req_per_s,valid,beyond_kv_capacity,invalid_reason,load_mode\n"
                    "256,64,10,True,False,,closed-loop\n"
                    "256,64,900,True,False,not drained,closed-loop\n", encoding="utf-8")
    assert read_capacity(path) == {(256, 64): 10}


def test_capacity_does_not_use_open_loop_as_closed_loop_baseline(tmp_path):
    path = tmp_path / "capacity.csv"
    path.write_text("prompt_len,max_tokens,req_per_s,valid,beyond_kv_capacity,load_mode\n"
                    "256,64,10,True,False,closed-loop\n"
                    "256,64,900,True,False,open-loop\n", encoding="utf-8")
    assert read_capacity(path) == {(256, 64): 10}


def test_drain_timeout_invalidates_replay_and_accounts_cancelled_request(tmp_path, monkeypatch):
    async def scenario():
        arrived = asyncio.Event()
        blocker = asyncio.Event()
        async def upstream(request):
            arrived.set()
            await blocker.wait()
            return web.Response()
        app = web.Application()
        app.router.add_post("/v1/completions", upstream)
        # First wait admits the request; second deterministically waits for its arrival.
        calls = 0
        async def dispatch(deadline, stop):
            nonlocal calls
            calls += 1
            if calls > 1:
                await asyncio.wait_for(arrived.wait(), 5)
        monkeypatch.setattr(driver, "wait_to", dispatch)
        monkeypatch.setattr(driver, "DRAIN_SECONDS", 0)
        async with serve(app) as url:
            try:
                result = await driver.run_replay([Arrival(0, 0, row(0))], 1, url, tmp_path)
            finally:
                blocker.set()
        assert result["drain_timed_out"]
        assert result["counts"]["cancelled"] == 1
        assert not result["valid"]
        assert "drain timed out" in result["invalid_reasons"]
        assert json.loads((tmp_path / "summary.json").read_text(encoding="utf-8")) == result
    asyncio.run(scenario())


@pytest.mark.parametrize("duration", [0, -1, math.nan, math.inf])
def test_invalid_replay_duration_rejected_before_outputs(tmp_path, monkeypatch, duration):
    async def should_not_dispatch(*args):
        pytest.fail("invalid duration reached dispatch")
    monkeypatch.setattr(driver, "wait_to", should_not_dispatch)
    with pytest.raises(ValueError, match="duration"):
        asyncio.run(driver.run_replay([], duration, "http://127.0.0.1:1", tmp_path / "out"))
    assert not (tmp_path / "out").exists()


def test_missing_required_coverage_cannot_clear_drift_alarm():
    tracker = DriftTracker(DriftConfig(1, 2, coverage_min=.8))
    bad = Observation(2, 1, "other", "in_dist", (2, 3))
    tracker.add(bad)
    assert tracker.add(bad).needs_recalibration
    for _ in range(10):
        result = tracker.add(Observation(1, 1, "other", "in_dist"))
        assert result.needs_recalibration
    good = Observation(1, 1, "other", "in_dist", (.9, 1.1))
    assert tracker.add(good).needs_recalibration
    assert not tracker.add(good).needs_recalibration


def test_better_model_still_above_fixed_gate_cannot_promote(fixture):
    fixture.incumbent.model.values.update({64: 3, 32: 3, 16: 3})
    fixture.candidate.values.update({64: 2, 32: 2, 16: 2})
    workflow = approved(fixture)
    assert workflow.refit(fixture.evidence, live_config=CONFIG)
    assert not workflow.shadow("independent-synthetic-window", WINDOW, live_config=CONFIG)
    assert workflow.incumbent is fixture.incumbent
    assert transitions(fixture)[-1]["reason"] == "candidate exceeds fixed median APE gate"


@pytest.mark.parametrize("kind", ["duplicate", "negative-index", "nan-time", "outside", "unsorted", "fractional-cap"])
def test_invalid_arrivals_refused_before_output(kind, tmp_path):
    arrivals = [Arrival(0, 0, row(0)), Arrival(1, .5, row(1))]
    cap = 2
    if kind == "duplicate": arrivals[1] = arrivals[0]
    if kind == "negative-index": arrivals[0] = Arrival(-1, 0, row(0))
    if kind == "nan-time": arrivals[0] = Arrival(0, math.nan, row(0))
    if kind == "outside": arrivals[1] = Arrival(1, 1, row(1))
    if kind == "unsorted": arrivals.reverse()
    if kind == "fractional-cap": cap = 1.5
    with pytest.raises(ValueError):
        asyncio.run(driver.run_replay(arrivals, 1, "http://127.0.0.1:1", tmp_path / "out", max_inflight=cap))
    assert not (tmp_path / "out").exists()


def test_goodput_excludes_synthetic_probe_requests(tmp_path):
    from eval.goodput import score
    path = tmp_path / "requests.csv"
    path.write_text("group,probe,ok,ttft_s,itl_s,started_s\n"
                    "lab,0,True,0.1,0.01,0\n"
                    "lab,1,True,0.1,0.01,0\n", encoding="utf-8")
    result = score(path, {"lab": (1, 1)}, 1)
    assert result["groups"]["lab"]["requests"] == 1
    assert result["covered_group_goodput_req_per_s"] == 1
