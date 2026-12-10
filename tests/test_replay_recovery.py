"""Replay lifecycle failures must not escape before child cleanup and final accounting."""
import asyncio
import json
import signal

import pytest
from aiohttp import web

from replay import driver
from replay.plan import Arrival
from test_replay import row, serve


def records(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def replay_children():
    return {task for task in asyncio.all_tasks() if "run_replay.<locals>" in task.get_coro().__qualname__}


@pytest.mark.parametrize("phase", ["dispatch", "drain"])
def test_parent_cancellation_finalizes_outputs_and_children(tmp_path, monkeypatch, phase):
    async def scenario():
        entered, release, draining = asyncio.Event(), asyncio.Event(), asyncio.Event()
        async def upstream(request):
            entered.set()
            await release.wait()
            return web.Response()
        app = web.Application()
        app.router.add_post("/v1/completions", upstream)
        real_wait = asyncio.wait
        if phase == "drain":
            calls = 0
            async def dispatch(deadline, stop):
                nonlocal calls
                calls += 1
                if calls > 1:
                    await entered.wait()
            async def wait(*args, **kwargs):
                draining.set()
                return await real_wait(*args, **kwargs)
            monkeypatch.setattr(driver, "wait_to", dispatch)
            monkeypatch.setattr(driver.asyncio, "wait", wait)
        handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
        async with serve(app) as url:
            task = asyncio.create_task(driver.run_replay([Arrival(0, 0, row(0))], 600, url, tmp_path))
            try:
                await asyncio.wait_for(entered.wait(), 5)
                if phase == "drain":
                    await asyncio.wait_for(draining.wait(), 5)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
                remaining = replay_children()
            finally:
                release.set()
                # Clean up even the broken implementation, without asyncio.run hiding leaks.
                for child in replay_children():
                    child.cancel()
                await asyncio.gather(*replay_children(), return_exceptions=True)
        assert not remaining
        summary = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
        assert not summary["valid"] and "replay cancelled" in summary["invalid_reasons"]
        assert summary["counts"]["cancelled"] == 1
        assert sum(summary["counts"].values()) + summary["unsent_on_stop"] == summary["planned"]
        assert [r["type"] for r in records(tmp_path / "events.jsonl")] == ["replay_start", "replay_stop"]
        assert len(records(tmp_path / "requests.jsonl")) == 1
        assert {sig: signal.getsignal(sig) for sig in handlers} == handlers
    asyncio.run(scenario())


def test_dispatch_exception_writes_invalid_summary_before_reraising(tmp_path, monkeypatch):
    async def broken(*args):
        raise RuntimeError("synthetic dispatch failure")
    monkeypatch.setattr(driver, "wait_to", broken)
    async def scenario():
        try:
            with pytest.raises(RuntimeError, match="synthetic dispatch failure"):
                await driver.run_replay([Arrival(0, 0, row(0))], 1, "http://127.0.0.1:1", tmp_path)
            remaining = replay_children()
        finally:
            for task in replay_children(): task.cancel()
            await asyncio.gather(*replay_children(), return_exceptions=True)
        assert not remaining
        summary = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
        assert not summary["valid"] and "dispatch failed" in summary["invalid_reasons"]
        assert summary["unsent_on_stop"] == 1
        assert summary["counts"] == {"ok": 0, "error": 0, "shed": 0, "cancelled": 0}
        assert [r["type"] for r in records(tmp_path / "events.jsonl")] == ["replay_start", "replay_stop"]
    asyncio.run(scenario())


@pytest.mark.parametrize("fault", ["cancel", "exception"])
def test_failure_before_request_task_starts_accounts_for_admitted_request(tmp_path, monkeypatch, fault):
    calls = 0
    async def fail_before_yield(deadline, stop):
        nonlocal calls
        calls += 1
        if calls == 2:
            if fault == "cancel":
                raise asyncio.CancelledError()
            raise RuntimeError("dispatch broke")
    monkeypatch.setattr(driver, "wait_to", fail_before_yield)
    async def scenario():
        error = asyncio.CancelledError if fault == "cancel" else RuntimeError
        with pytest.raises(error):
            await driver.run_replay([Arrival(0, 0, row(0)), Arrival(1, 0.1, row(1))],
                                    1, "http://127.0.0.1:1", tmp_path)
        assert not replay_children()
    asyncio.run(scenario())
    summary = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
    assert summary["counts"]["cancelled"] == 1
    assert summary["unsent_on_stop"] == 1
    saved = records(tmp_path / "requests.jsonl")
    assert len(saved) == 1 and saved[0]["sent_s"] is None


def test_repeated_cancellation_does_not_interrupt_child_cleanup(tmp_path, monkeypatch):
    async def scenario():
        streaming, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        async def stream(*args):
            streaming.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaning.set()
                await release.wait()
        monkeypatch.setattr(driver, "read_completion_stream", stream)
        async def upstream(request):
            return web.Response(text="unused")
        app = web.Application()
        app.router.add_post("/v1/completions", upstream)
        async with serve(app) as url:
            task = asyncio.create_task(driver.run_replay([Arrival(0, 0, row(0))], 600, url, tmp_path))
            try:
                await asyncio.wait_for(streaming.wait(), 5)
                task.cancel()
                await asyncio.wait_for(cleaning.wait(), 5)
                task.cancel()
                await asyncio.sleep(0)
                assert not task.done()
            finally:
                release.set()
                with pytest.raises(asyncio.CancelledError):
                    await task
        assert not replay_children()
    asyncio.run(scenario())
    summary = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
    assert summary["counts"]["cancelled"] == 1
    assert not summary["valid"]
    assert len(records(tmp_path / "requests.jsonl")) == 1
    assert records(tmp_path / "events.jsonl")[-1]["type"] == "replay_stop"


def test_request_task_exception_is_recorded_before_reraising(tmp_path, monkeypatch):
    def broken(self, item):
        raise RuntimeError("synthetic prompt error")
    monkeypatch.setattr(driver.Prompts, "build", broken)
    async def scenario():
        with pytest.raises(RuntimeError, match="synthetic prompt error"):
            await driver.run_replay([Arrival(0, 0, row(0))], 600, "http://127.0.0.1:1", tmp_path)
        assert not replay_children()
    asyncio.run(scenario())
    summary = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
    assert summary["counts"]["error"] == 1
    assert "request task failed" in summary["invalid_reasons"]
    assert len(records(tmp_path / "requests.jsonl")) == 1
