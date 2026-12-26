import asyncio
from dataclasses import replace
import json

import aiohttp
from aiohttp import web
import numpy as np
import pytest
import yaml

from forecast import burst, burst_log
from gateway import late
from gateway.app import create_app, load_config
from scripts.late_sim import BURSTS, QUIET, replay
from tests.test_gateway import CONFIG, serve, stream_bytes

ON = {"target_s": 3.0, "seconds_per_token": 5e-5}


def test_expected_wait_is_the_sum_that_j6_scores():
    """J6 tests forecast.burst. Its result only speaks for the Gateway if both compute the same number."""
    assert late.SECONDS_PER_TOKEN == burst.SECONDS_PER_TOKEN
    rng = np.random.default_rng(1)
    arrival = np.sort(rng.uniform(0, 60, 400))
    ttft, prompt = rng.uniform(0.1, 9, 400), rng.integers(16, 3400, 400).astype(float)
    unread, leaves, got = late.Unread(late.SECONDS_PER_TOKEN), [], []
    events = sorted([(t, 1, i) for i, t in enumerate(arrival)] + [(t, 0, i) for i, t in enumerate(arrival + ttft)])
    leaves = {}
    for _, arrives, i in events:
        if arrives:
            got.append(unread.expect(prompt[i]))
            leaves[i] = unread.enter(prompt[i])
        else:
            leaves[i]()
            leaves[i]()  # the Gateway may call it twice
    np.testing.assert_allclose(got, burst.unread(arrival, ttft, prompt) * burst.SECONDS_PER_TOKEN)
    assert unread.tokens == 0


def test_two_servers_read_twice_as_fast():
    assert late.Unread(0.01).expect(100, servers=2) == pytest.approx(0.5)


def test_settings(tmp_path):
    assert load_config(CONFIG).late_warning is None
    assert late.parse_late_warning({}) == late.LateWarning(3.0, 5e-5, False)
    for bad in ([], {"limit": 1}, {"target_s": 0}, {"target_s": True}, {"seconds_per_token": float("nan")}, {"refuse": "yes"},
                {"learn_tokens": 1}):
        with pytest.raises(ValueError, match="late_warning"):
            late.parse_late_warning(bad)
    data = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    data.update(slos_path=str(CONFIG.parent / "slos.yaml"), late_warning=ON)
    if data.get("policy_path"):
        data["policy_path"] = str(CONFIG.parent / data["policy_path"])
    path = tmp_path / "gateway.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    assert load_config(path).late_warning == late.LateWarning(3.0, 5e-5, False)
    path.write_text(yaml.safe_dump({**data, "fair_queue": {"max_pending_tokens": 10}}), encoding="utf-8")
    with pytest.raises(ValueError, match="fair_queue"):
        load_config(path)


def burst_of_three(tmp_path, refuse, learn=False):
    """Each prompt is 10 tokens at 0.02 s: the third of three expects 0.6 s, over the target of 0.5 s."""
    reached = []

    async def complete(request):
        reached.append((await request.json())["model"])
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        await asyncio.sleep(0.3)
        for data in stream_bytes(False):
            await response.write(data)
        return response

    async def run():
        upstream = web.Application()
        upstream.router.add_post("/v1/completions", complete)
        async with serve(upstream) as url:
            config = replace(load_config(CONFIG), upstream_url=url, log_path=tmp_path / "log.jsonl",
                             late_warning=late.LateWarning(0.5, 0.02, refuse, learn))
            async with serve(create_app(config)) as gateway, aiohttp.ClientSession() as client:
                async def send(name):
                    async with client.post(gateway + "/v1/completions", headers={"X-Group": "chat"},
                                           json={"model": name, "prompt": "x" * 40, "max_tokens": 3}) as reply:
                        await reply.read()
                        return reply.status, reply.headers.get("Retry-After")
                tasks = []
                for name in "abc":
                    tasks.append(asyncio.create_task(send(name)))
                    await asyncio.sleep(0.05)
                replies = await asyncio.gather(*tasks)
                replies.append(await send("d"))  # all three have left the count
                async with client.get(gateway + "/metrics") as reply:
                    metrics = await reply.text()
        return replies, metrics

    replies, metrics = asyncio.run(run())
    rows = [json.loads(line) for line in (tmp_path / "log.jsonl").read_text().splitlines()]
    return reached, replies, {row["model"]: row for row in rows}, metrics


def test_gateway_writes_the_expected_wait_and_changes_nothing_else(tmp_path):
    reached, replies, rows, metrics = burst_of_three(tmp_path, refuse=False)
    assert reached == list("abcd") and replies == [(200, None)] * 4
    assert [rows[name]["expected_wait_s"] for name in "abcd"] == pytest.approx([0.2, 0.4, 0.6, 0.2])
    result = burst_log.report([tmp_path / "log.jsonl"], 0.5)
    assert (result["requests"], result["flagged"], result["hit"]) == (4, 1, 0)  # this server was faster than 0.02 s per token
    assert 'gateway_expected_late_total{group="other"} 1.0' in metrics or 'gateway_expected_late_total{group="chat"} 1.0' in metrics


def test_gateway_learns_the_size_of_prompts_from_vllm(tmp_path):
    """The server says 7 tokens where the Gateway estimates 10. Only a request that has ended can teach that."""
    _, _, rows, _ = burst_of_three(tmp_path, refuse=False, learn=True)
    assert [rows[name]["expected_wait_s"] for name in "abcd"] == pytest.approx([0.2, 0.4, 0.6, 0.14])


def test_gateway_refuses_only_the_request_that_would_be_late(tmp_path):
    reached, replies, rows, _ = burst_of_three(tmp_path, refuse=True)
    assert reached == list("abd")
    assert replies == [(200, None), (200, None), (503, "1"), (200, None)]
    assert rows["c"]["http_code"] == 503 and rows["c"]["refused_late"] is True


def test_a_prompt_that_no_wait_can_help_is_not_refused(tmp_path):
    async def run():
        upstream = web.Application()

        async def complete(request):
            return web.Response(body=b"".join(stream_bytes(False)), content_type="text/event-stream")
        upstream.router.add_post("/v1/completions", complete)
        async with serve(upstream) as url:
            config = replace(load_config(CONFIG), upstream_url=url, log_path=tmp_path / "log.jsonl",
                             late_warning=late.LateWarning(0.5, 0.02, True))
            async with serve(create_app(config)) as gateway, aiohttp.ClientSession() as client:
                async with client.post(gateway + "/v1/completions", headers={"X-Group": "chat"},
                                       json={"model": "m", "prompt": "x" * 400, "max_tokens": 3}) as reply:
                    return reply.status
    assert asyncio.run(run()) == 200


def test_simulated_refusals_shorten_the_wait_of_the_rest():
    rows = QUIET + BURSTS["long prompts"]
    off, none = replay(rows)
    on, refused = replay(rows, late.LateWarning(refuse=True))
    assert none == 0 and len(on) + refused == len(rows)
    assert sum(t <= 3 for t in on) > sum(t <= 3 for t in off)


def write_log(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def row(at, ttft, expected, e2e=9.0, **more):
    return {"ts_start": at, "ttft_s": ttft, "e2e_s": e2e, "expected_wait_s": expected, **more}


def test_report_scores_the_first_wave_only(tmp_path):
    log = write_log(tmp_path / "log.jsonl", [
        row(1000, 5, 4), row(1001, 5, 1), row(1002, 1, 4),       # hit, missed, false flag
        row(1002.5, None, 4, e2e=30),                              # no first token in 30 s: late, a hit
        row(1002.6, None, 4, e2e=0.1),                             # hung up after 0.1 s: nobody knows
        row(1050, 9, 9),                                           # the burst is visible by now
        {"ts_start": 1.0, "ttft_s": 9, "e2e_s": 9}])               # written while the setting was off
    result = burst_log.report([log], 3.0)
    assert {k: result[k] for k in ("requests", "slow", "flagged", "hit", "bursts", "caught", "unknown", "without_flag")} == {
        "requests": 4, "slow": 3, "flagged": 3, "hit": 2, "bursts": 1, "caught": 1, "unknown": 1, "without_flag": 1}


def test_report_refuses_a_log_it_cannot_judge(tmp_path):
    with pytest.raises(ValueError, match="late_warning"):
        burst_log.report([write_log(tmp_path / "off.jsonl", [{"ts_start": 1, "ttft_s": 1, "e2e_s": 1}])], 3.0)
    with pytest.raises(ValueError, match="refuse"):
        burst_log.report([write_log(tmp_path / "on.jsonl", [row(1, None, 4, 0.0, refused_late=True)])], 3.0)
