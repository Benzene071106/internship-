import asyncio
from pathlib import Path
import re
from subprocess import CompletedProcess
import sys

import aiohttp
import pytest

from stress import scorecard_gpu
from stress.scorecard import ROOT, WARM_UP_S
from stress.scorecard_gpu import EVENTS, Vllm, gate

linux = pytest.mark.skipif(sys.platform != "linux", reason="uses /proc and process groups, as on the GPU host")


def test_plan_matches_the_document():
    text = (ROOT / "docs/scorecard_gpu.md").read_text(encoding="utf-8")
    rows = re.findall(r"^\| \d+ \| `([\w-]+)` \| [^|]+ \| ([\w ,]+) \| (\d+) s \| (\d+) s \|", text, re.M)
    tiers = {"page": "page", "ticket": "ticket, no page", "none": "stay quiet"}
    assert rows == [(event.name, tiers[event.tier], str(event.seconds), str(event.recovery)) for event in EVENTS]
    assert (WARM_UP_S + sum(event.seconds + event.recovery for event in EVENTS)) / 60 < 100


@pytest.mark.parametrize("reading, functional, starts", [
    ("900, 183000, 0", False, True), ("2049, 183000, 0", False, False), ("900, 183000, 30", False, False),
    ("16041, 183000, 0", False, False), ("16041, 183000, 0", True, True), ("16041, 183000, 45", True, False),
    ("100000, 183000, 0", True, False),
])
def test_gate(monkeypatch, reading, functional, starts):
    monkeypatch.setattr(scorecard_gpu.subprocess, "run", lambda *args, **_: CompletedProcess(args, 0, reading, ""))
    if starts:
        assert gate(functional)["memory_used_mib"] == int(reading.split(",")[0])
    else:
        with pytest.raises(SystemExit, match="GPU gate refused"):
            gate(functional)


@linux
def test_a_paused_engine_hangs_while_the_server_still_answers(tmp_path):
    async def run():
        (tmp_path / "server").mkdir()
        vllm = Vllm(tmp_path / "server" / "start-01", (sys.executable, "-m", "stress.fake_vllm"), {})
        await vllm.start()
        base = f"http://{vllm.address}"
        try:
            async with aiohttp.ClientSession() as session:
                async def complete(wait):
                    async with session.post(base + "/v1/completions", json={"max_tokens": 2},
                                            timeout=aiohttp.ClientTimeout(total=wait)) as reply:
                        return b"[DONE]" in await reply.read()
                assert await complete(5)
                vllm.pause()
                assert vllm.paused and vllm.pid not in vllm.paused
                with pytest.raises(TimeoutError):
                    await complete(1)
                async with session.get(base + "/metrics") as reply:
                    assert reply.status == 200
                vllm.resume()
                assert await complete(5)
                vllm.crash()
                await asyncio.wait_for(vllm.child.wait(), 5)
                with pytest.raises(aiohttp.ClientError):
                    await complete(1)
        finally:
            await vllm.stop()
        return vllm
    vllm = asyncio.run(run())
    assert vllm.kv_tokens == 348160 and not Path(f"/proc/{vllm.pid}/cwd").exists()


@linux
def test_stop_kills_a_paused_server(tmp_path):
    async def run():
        (tmp_path / "server").mkdir()
        vllm = Vllm(tmp_path / "server" / "start-01", (sys.executable, "-m", "stress.fake_vllm"), {})
        await vllm.start()
        vllm.pause()
        pids = [vllm.pid, *vllm.paused]
        await asyncio.wait_for(vllm.stop(), 10)
        return pids
    pids = asyncio.run(run())
    assert len(pids) > 1 and not any(Path(f"/proc/{pid}/cwd").exists() for pid in pids)  # A zombie has no directory.


def test_another_seed_only_changes_the_order():
    from stress.scorecard_gpu import EVENTS, plan
    assert plan(1) == EVENTS
    names = [event.name for event in plan(2)]
    assert names == ["quiet", "traffic-triples", "gateway-crash", "clients-give-up", "gpu-exporter-dies", "tenant-floods-the-gpu",
                     "tenant-over-cap", "engine-hangs", "vllm-crash"]  # As in docs/scorecard_gpu.md.
    assert sorted(names) == sorted(event.name for event in EVENTS)
