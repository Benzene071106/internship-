import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
import csv
from hashlib import sha256
import json
from pathlib import Path
import signal

from aiohttp import web
import pytest
import yaml

from gateway.app import create_app, load_config
from replay import driver
from replay.__main__ import main
from replay.driver import Prompts, run_replay
from replay.plan import Arrival, select
from twinpipe.burstgpt import BurstGPTRow


ROOT = Path(__file__).resolve().parents[1]
BOUNDARY = 4060800


def row(ts, group="ChatGPT-API log", prompt=16):
    return BurstGPTRow(ts, "ChatGPT", prompt, 3, prompt + 3, "API log", group)


def trace(tmp_path, timestamps):
    config = yaml.safe_load((ROOT / "configs/burstgpt_split.yaml").read_text(encoding="utf-8"))
    path = tmp_path / "synthetic.csv"
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(config["columns"])
        for timestamp in timestamps:
            writer.writerow((timestamp, "ChatGPT", 16, 3, 19, "API log"))
    config.update(sha256=sha256(path.read_bytes()).hexdigest(), rows=len(timestamps))
    cfg = tmp_path / "split.yaml"
    cfg.write_text(yaml.safe_dump(config), encoding="utf-8")
    return path, cfg, config


@asynccontextmanager
async def serve(app):
    runner = web.AppRunner(app, access_log=None, handler_cancellation=True)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        yield f"http://127.0.0.1:{runner.addresses[0][1]}"
    finally:
        await runner.cleanup()


@asynccontextmanager
async def upstream(on_request):
    async def complete(request):
        body = await request.json()
        await on_request(request, body)
        assert body["stream"] is True and body["stream_options"]["include_usage"] is True
        assert body["max_tokens"] == body["min_tokens"] == 3
        assert body["ignore_eos"] is True and body["temperature"] == 0
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        await response.write(b'data: {"choices":[{"text":"xyz","index":0}]}\n\n'
                             b'data: {"choices":[],"usage":{"completion_tokens":3}}\n\n'
                             b'data: [DONE]\n\n')
        return response

    app = web.Application()
    app.router.add_post("/v1/completions", complete)
    async with serve(app) as url:
        yield url


def lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_schedule_100_requests_at_compression_60(tmp_path, monkeypatch):
    path, _, config = trace(tmp_path, [i * 2 for i in range(100)])
    arrivals, duration = select(path, config, "fit", 0, 200, 60)
    origin = now = 100.0
    deadlines = []
    observed = []

    async def run():
        received = asyncio.Queue()

        async def advance(deadline, stop):
            nonlocal now
            assert not stop.is_set()
            if deadlines:
                # Hold virtual time until the request at the preceding tick arrived.
                await asyncio.wait_for(received.get(), 5)
            assert deadline >= now
            deadlines.append(deadline)
            now = deadline

        async def capture(request, body):
            observed.append(now - origin)
            received.put_nowait(None)

        monkeypatch.setattr(driver, "perf_counter", lambda: now)
        monkeypatch.setattr(driver, "wait_to", advance)
        async with upstream(capture) as url:
            settings = load_config(ROOT / "configs/gateway.yaml")
            app = create_app(replace(settings, upstream_url=url, log_path=tmp_path / "gateway.jsonl"))
            async with serve(app) as gateway:
                return await run_replay(arrivals, duration, gateway, tmp_path / "out")

    summary = asyncio.run(run())
    offsets = [2 * i / 60 for i in range(100)]
    assert deadlines == pytest.approx([origin + offset for offset in offsets] + [origin + 200 / 60])
    assert observed == pytest.approx(offsets)
    assert summary["counts"]["ok"] == 100 and summary["valid"]
    records = lines(tmp_path / "out/requests.jsonl")
    assert all(record["send_lag_s"] == pytest.approx(0, abs=1e-12) for record in records)
    assert {record["trace_id"] for record in records} == {f"fit-{i}" for i in range(100)}
    assert all(record["output_tokens"] == 3 for record in records)
    assert {item["probe"] for item in lines(tmp_path / "gateway.jsonl")} == {"0"}


def test_slow_first_request_does_not_delay_second(tmp_path):
    async def run():
        second_arrived = asyncio.Event()

        async def capture(request, body):
            if request.headers["X-Trace-Id"] == "fit-0":
                await asyncio.wait_for(second_arrived.wait(), 1)
            else:
                second_arrived.set()

        arrivals = [Arrival(0, 0, row(0)), Arrival(1, 0.06, row(1))]
        async with upstream(capture) as url:
            return await run_replay(arrivals, 0.15, url, tmp_path)

    summary = asyncio.run(run())
    assert summary["counts"]["ok"] == 2
    records = {record["trace_id"]: record for record in lines(tmp_path / "requests.jsonl")}
    assert records["fit-1"]["sent_s"] < records["fit-0"]["sent_s"] + records["fit-0"]["e2e_s"]
    assert records["fit-1"]["send_lag_s"] < 0.020


def test_shed_by_group_and_deterministic_prompts(tmp_path):
    observed = []

    async def run(out):
        async def capture(request, body):
            observed.append((request.headers["X-Trace-Id"], body["prompt"]))
            await asyncio.sleep(0.05)

        arrivals = [Arrival(i, 0, row(0, "A" if i % 2 == 0 else "B")) for i in range(5)]
        async with upstream(capture) as url:
            return await run_replay(arrivals, 0.12, url, out, max_inflight=2, seed=7)

    summary = asyncio.run(run(tmp_path / "first"))
    asyncio.run(run(tmp_path / "repeat"))
    assert dict(observed[:2]) == dict(observed[2:])
    assert observed[0][1][0] != observed[1][1][0]
    assert all(len(prompt) == 16 for _, prompt in observed)
    assert summary["counts"]["ok"] == 2
    assert summary["shed_by_group"] == {"A": 2, "B": 1}
    records = lines(tmp_path / "first/requests.jsonl")
    assert {record["trace_id"] for record in records if record["status"] == "shed"} == {
        "fit-2", "fit-3", "fit-4",
    }
    assert all(record["sent_s"] is None for record in records if record["status"] == "shed")


def test_nonce_stays_unique_when_first_token_wraps():
    arrivals = [Arrival(0, 0, row(0, prompt=1)), Arrival(1, 0, row(0)),
                Arrival(29001, 0, row(0))]
    prompts = Prompts(arrivals, 7)
    singleton, first, wrapped = (prompts.build(item) for item in arrivals)
    assert singleton[0] not in (first[0], wrapped[0])
    assert first[0] == wrapped[0] and first[:2] != wrapped[:2]


def test_sigterm_stops_new_sends_and_finishes_output(tmp_path):
    async def run():
        async def capture(request, body):
            signal.raise_signal(signal.SIGTERM)
            await asyncio.sleep(0.03)

        arrivals = [Arrival(0, 0, row(0)), Arrival(1, 0.5, row(1))]
        async with upstream(capture) as url:
            return await run_replay(arrivals, 1, url, tmp_path)

    summary = asyncio.run(run())
    assert summary["unsent_on_stop"] == 1 and summary["counts"]["ok"] == 1
    assert summary["invalid_reasons"] == ["replay interrupted"]
    assert summary["client_cpu_pct_max"] is None
    assert summary["client_cpu_pct_mean"] is None
    assert len(lines(tmp_path / "requests.jsonl")) == 1
    assert [event["type"] for event in lines(tmp_path / "events.jsonl")] == ["replay_start", "replay_stop"]
    assert json.loads((tmp_path / "summary.json").read_text()) == summary


def test_plan_is_offline_and_refuses_heldout(tmp_path, capsys, monkeypatch):
    path, cfg, _ = trace(tmp_path, [0, 60, BOUNDARY])
    def no_network(*args, **kwargs):
        pytest.fail("offline plan tried to create a client session")

    monkeypatch.setattr("aiohttp.ClientSession", no_network)
    options = ["--data", str(path), "--config", str(cfg), "--compression", "60"]
    cap = tmp_path / "capacity.csv"
    cap.write_text("prompt_len,max_tokens,concurrency,req_per_s,valid,beyond_kv_capacity\n"
                   "16,3,3,0.5,True,False\n16,3,32,100,True,True\n16,3,64,200,False,False\n")
    assert main(["plan", *options, "--part", "fit", "--start-s", "0", "--end-s", "120",
                 "--capacity-csv", str(cap)]) == 0
    text = capsys.readouterr().out
    assert "Fit plan: 2 requests over 2.000 real seconds" in text
    assert "mean=60.00, p95=60.00, max=60.00" in text
    assert "Tokens/s: in=16.00, out=3.00" in text
    assert ">80% 100.00%, >100% 100.00%" in text

    held = [*options, "--start-s", str(BOUNDARY), "--end-s", str(BOUNDARY + 120)]
    with pytest.raises(SystemExit, match="2"):
        main(["plan", *held, "--part", "heldout"])
    assert "plan can only use fit data" in capsys.readouterr().err
    with pytest.raises(SystemExit, match="2"):
        main(["run", *held, "--gateway", "http://127.0.0.1:8001", "--out", str(tmp_path / "no-output")])
    assert "select --part heldout explicitly" in capsys.readouterr().err



def test_short_run_with_excessive_send_lag_has_no_cpu_rule(tmp_path, monkeypatch):
    from time import sleep

    original = Prompts.build

    def slow_prompt(self, item):
        sleep(0.060)
        return original(self, item)

    monkeypatch.setattr(Prompts, "build", slow_prompt)

    async def run():
        async def capture(request, body):
            pass

        async with upstream(capture) as url:
            return await run_replay([Arrival(0, 0, row(0))], 0.12, url, tmp_path)

    summary = asyncio.run(run())
    assert summary["counts"]["ok"] == 1
    assert summary["send_lag_p99_s"] > 0.050
    assert summary["client_cpu_pct"] is None
    assert not summary["valid"]
    assert summary["invalid_reasons"] == ["send_lag p99 > 50 ms"]


def test_hot_full_dispatch_interval_invalidates_run(tmp_path, monkeypatch):
    from time import perf_counter

    monkeypatch.setattr("replay.driver.CPU_INTERVAL_S", 0.05)
    monkeypatch.setattr("replay.driver.process_time", lambda: 2 * perf_counter())

    async def run():
        async def capture(request, body):
            pass

        async with upstream(capture) as url:
            return await run_replay([Arrival(0, 0, row(0))], 0.13, url, tmp_path)

    summary = asyncio.run(run())
    assert summary["client_cpu_pct_max"] == pytest.approx(200, abs=5)
    assert summary["client_cpu_pct_mean"] == pytest.approx(200, abs=5)
    assert "client CPU > 85%" in summary["invalid_reasons"]
    assert not summary["valid"]
