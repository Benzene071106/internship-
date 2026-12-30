import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from aiohttp import web
import pytest

from enginesim import Engine
from scripts import model_sweep as j4, probe_client as client, second_model as second
from stress.mock_vllm import serve

ROOT = Path(__file__).resolve().parents[1]


def test_the_document_holds_the_predictions():
    assert second.table() in (ROOT / "docs/evidence/second_model_repeat_prereg.md").read_text(encoding="utf-8")


def test_the_cells_are_new():
    cells = second.schedule()
    assert [c["kind"] for c in cells].count("clients") == 12 and len(cells) == 18
    assert not {(c["prompt"], c["output"]) for c in cells} & {*j4.SHAPES, *second.FIRST_RUN}
    assert max(c["level"] for c in cells if c["kind"] == "clients") <= j4.MAX_SEQS


def test_the_new_calibration_removes_the_miss_of_j4_on_its_own_cells():
    """Not a proof: one constant was set on these cells."""
    record = json.loads((ROOT / "configs/engine_qwen3_30b_a3b.json").read_text(encoding="utf-8"))
    old = Engine(**record["j4_engine"])
    changed = {name for name, value in record["engine"].items() if value != record["j4_engine"][name]}
    assert changed == {"decode_context_s", "slow_token_s"}
    measured = {(1536, 512, 594): 16.80, (2048, 640, 452): 17.71, (2048, 128, 838): 42.81}
    for cell, actual in measured.items():
        assert abs(j4.predict(cell, second.FROZEN) / actual - 1) < 0.06 < abs(j4.predict(cell, old) / actual - 1)


@pytest.mark.parametrize("context_s", [0.0, 1.5e-7, 6e-7])
def test_fit_finds_the_cost_that_j4_had_to_assume(context_s):
    true = replace(second.FROZEN, decode_context_s=context_s, decode_s=8e-6)
    reads = {n + extra: true.ingest_s + (n + extra) * true.ingest_token_s + true.step_time(n + extra, 0, 0) for n in j4.READS for extra in (0, 1)}
    generates = {(count, prompt): true.step_time(0, count, count * (prompt + j4.GENERATE_OUTPUT // 2)) for count, prompt in j4.GENERATES}
    beside = {(count, prompt): [(size, count * (prompt + done), true.ingest_s + size * true.ingest_token_s
                                 + true.step_time(0, count, count * (prompt + done)) / 2 + true.step_time(size, count, count * (prompt + done)))
                                for size in (512, 513, 2048, 2051) for done in (100, 500)] for count, prompt in second.BESIDE}
    fitted = second.fit(reads, generates, beside, true.kv_tokens)
    assert fitted.decode_context_s == pytest.approx(context_s, rel=0.03, abs=2e-9)


def cells(factor, failed=0):
    rows = [{"kind": kind, "actual_p95_s": 1.0, "predicted_p95_s": {"frozen": factor, "short": factor, "j4": 1.3}} for kind in ["clients"] * 12 + ["random"] * 6]
    return [{**row, "actual_p95_s": None} if n < failed else row for n, row in enumerate(rows)]


def test_verdicts():
    assert second.verdict(cells(1.05))["frozen"]["verdict"] == "PASS"
    result = second.verdict(cells(1.12))
    assert result["frozen"]["verdict"] == "FAIL" and result["short"]["verdict"] == "PASS" and "verdict" not in result["j4"]
    assert second.verdict(cells(1.05, failed=5))["frozen"]["verdict"] == "PASS"
    assert second.verdict(cells(1.05, failed=7))["frozen"]["verdict"] == "FAIL"


def test_what_ended_just_before_a_visitor_is_measured_again(tmp_path):
    for name, ended in (("calibration", 100), ("cell-00", 990), ("cell-01", 1002)):
        (tmp_path / f"{name}.json").write_text(json.dumps({"ended": ended}))
    second.drop_disturbed(tmp_path)
    (tmp_path / "disturbed").write_text("1000\n")
    second.drop_disturbed(tmp_path)
    assert sorted(path.name for path in tmp_path.glob("*.json")) == ["calibration.json", "cell-01.json"]


@pytest.mark.parametrize(("model", "size", "message"), [("a/b", "1,216,304", "INVALID"), (second.MODEL, "443,536", "INVALID")])
def test_another_server_is_refused_before_any_request(tmp_path, capsys, model, size, message):
    log = tmp_path / "vllm.log"
    log.write_text(f"GPU KV cache size: {size} tokens\n")
    with pytest.raises(SystemExit):
        second.main(["--base", "http://127.0.0.1:9", "--model", model, "--vllm-log", str(log), "--out", str(tmp_path / "out")])
    assert message in capsys.readouterr().err


@pytest.fixture
def launcher(tmp_path):
    """The real launcher with a stand-in for vLLM's start, the GPU and the measurement."""
    if sys.platform != "linux":
        pytest.skip("DGX launcher uses Linux tools")
    clone = tmp_path / "clone"
    for folder in ("scripts", "b200"):
        (clone / folder).mkdir(parents=True)
    shutil.copy(ROOT / "scripts/second_model.sh", clone / "scripts")
    (tmp_path / "hf/hub/models--Qwen--Qwen3-30B-A3B-FP8/snapshots/1").mkdir(parents=True)
    (tmp_path / "hf/hub/models--Qwen--Qwen3-30B-A3B-FP8/snapshots/1/config.json").write_text("{}")
    (clone / "b200/full_sweep.sh").write_text("""
trap 'echo 15324 > "$HOME/used"; exit 0' TERM
mkdir -p "$OUT"; echo 173530 > "$HOME/used"; echo "$MODEL $MAX_SEQS $SHARED_BASELINE_MIB" > "$HOME/started"
printf '%s\\n' http://127.0.0.1:8000 alias 1 0 GPU-1 /the/vllm.log > "$OUT/queue-server.ready"
while :; do sleep 0.05; done
""")
    for name, body in {"nvidia-smi": 'if [[ $* == *utilization* ]]; then echo "$(cat "$HOME/used"), 0"; else cat "$HOME/used"; fi',
                       "vllm": "", "python3": 'echo "$*" >> "$HOME/ran"; source "$HOME/measure"'}.items():
        path = tmp_path / "bin" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"#!/bin/bash\n{body}\n")
        path.chmod(0o755)
    (tmp_path / "used").write_text("15324\n")
    (tmp_path / "measure").write_text('echo "{}" > "$HOME/out/result.json"\n')

    def run(*args):
        return subprocess.run(["bash", "scripts/second_model.sh", "--out", str(tmp_path / "out"), *args], cwd=clone, capture_output=True, text=True, timeout=60,
                              env={**os.environ, "HOME": str(tmp_path), "HF_HOME": str(tmp_path / "hf"), "PATH": f"{tmp_path}/bin:/usr/bin:/bin",
                                   "SAMPLE_S": "0", "WATCH_S": "0.1"})
    return tmp_path, run


def test_launcher_measures_and_stops_its_server(launcher):
    home, run = launcher
    result = run("--resume")
    assert result.returncode == 0 and (home / "out/result.json").exists(), result.stdout + result.stderr
    assert (home / "started").read_text() == f"{second.MODEL} 2048 15324\n" and (home / "used").read_text() == "15324\n"
    assert "--resume" in (home / "ran").read_text() and "--vllm-log /the/vllm.log" in (home / "ran").read_text()


def test_launcher_passes_quick_on(launcher):
    home, run = launcher
    assert run("--quick").returncode == 0
    assert "--quick" in (home / "ran").read_text() and "--resume" not in (home / "ran").read_text()


def test_launcher_gives_way_to_a_visitor(launcher):
    home, run = launcher
    (home / "measure").write_text('echo 175000 > "$HOME/used"; exec sleep 30\n')
    result = run()
    assert result.returncode == 1 and "PAUSED: someone else came (175000 MiB" in result.stdout
    assert (home / "out/disturbed").exists() and not (home / "out/result.json").exists() and (home / "used").read_text() == "15324\n"


@pytest.mark.parametrize("used", ["40000", ""])
def test_launcher_does_not_start_on_a_busy_gpu(launcher, used):
    home, run = launcher
    (home / "used").write_text(used + "\n")
    assert "PAUSED: the GPU is in use" in run().stdout and not (home / "started").exists()


def test_every_request_gets_its_own_connection():
    """In the first run, requests failed on connections that vLLM had just closed."""
    seen = set()

    async def answer(request):
        seen.add(request.transport.get_extra_info("peername"))
        return web.Response()

    async def main():
        app = web.Application()
        app.router.add_get("/", answer)
        async with serve(app) as base, client.session() as http:
            for _ in range(3):
                async with http.get(base) as response:
                    await response.read()
    asyncio.run(main())
    assert len(seen) == 3


def test_a_failed_cell_does_not_go_on_beside_the_next_one(tmp_path, monkeypatch):
    sending, beside = set(), []

    async def ask(http, base, model, prompt, output, salt, start=None):
        if len(prompt) == 700 and len(sending) == 3:
            raise client.aiohttp.ServerDisconnectedError
        if len(prompt) == 800:
            beside.append(len(sending))
            return 1.0, None
        sending.add(salt := object())
        try:
            await asyncio.sleep(0.05)
        finally:
            sending.discard(salt)
        return 1.0, None

    async def health(_):
        return web.Response()

    async def main():
        app = web.Application()
        app.router.add_get("/health", health)
        async with serve(app) as base:
            cells = [{"kind": "clients", "prompt": 700, "output": 9, "level": 4}, {"kind": "random", "prompt": 800, "output": 9, "level": 20.0}]
            (tmp_path / "calibration.json").write_text(json.dumps({"predictions_p95_s": [{"frozen": 1.0, "short": 1.0, "j4": 1.0}] * 2}))
            return await second.run(base, "m", 1, tmp_path, cells, duration=1)
    monkeypatch.setattr(client, "ask", ask)
    monkeypatch.setattr(second, "AFTER_FAILURE_S", 0)
    result = asyncio.run(main())
    assert [cell["actual_p95_s"] for cell in result["cells"]] == [None, 1.0] and beside and not any(beside)


def test_an_answer_without_visible_text_is_an_answer():
    """Random prompts now and then get only special tokens. In the first run that made two cells fail."""
    async def stream(count):
        for data in ['{"choices":[{"text":""}]}'] * 3 + [json.dumps({"choices": [], "usage": {"completion_tokens": count}}), "[DONE]"]:
            yield f"data: {data}\n".encode()
    ttft, gap = asyncio.run(client.read_answer(stream(3), client.perf_counter(), 3))
    assert 0 <= ttft < 1 and gap >= 0
    with pytest.raises(RuntimeError, match="2 tokens, not 3"):
        asyncio.run(client.read_answer(stream(2), client.perf_counter(), 3))


def test_the_quick_test_has_its_own_plan_and_new_cells():
    assert second.table(quick=True) in (ROOT / "docs/evidence/quick_calibration_prereg.md").read_text(encoding="utf-8")
    cells = second.schedule(quick=True)
    assert [c["kind"] for c in cells].count("clients") == 6 and len(cells) == 12 and {c["seed"] for c in cells} == {second.QUICK_SEED}
    assert not {(c["prompt"], c["output"]) for c in cells} & {*j4.SHAPES, *second.FIRST_RUN, *second.SECOND_RUN}


def test_the_time_to_send_answers_is_not_work_of_the_step():
    """Probes with a delay of 60 microseconds for each generating request: the fit takes it for work, the repair does not."""
    true = replace(second.FROZEN, decode_s=second.FROZEN.generate_request_s - second.FROZEN.token_s)
    reads = {n + extra: true.ingest_s + (n + extra) * true.ingest_token_s + true.step_time(n + extra, 0, 0) for n in j4.READS for extra in (0, 1)}
    generates = {(count, prompt): true.step_time(0, count, count * (prompt + j4.GENERATE_OUTPUT // 2)) for count, prompt in j4.GENERATES}
    beside = {(count, prompt): [(size, count * (prompt + done), true.ingest_s + size * true.ingest_token_s + 60e-6 * count
                                 + true.step_time(0, count, count * (prompt + done)) / 2 + true.step_time(size, count, count * (prompt + done)))
                                for size in (512, 513, 2048, 2051) for done in (100, 500)] for count, prompt in second.BESIDE}
    fitted = second.fit(reads, generates, beside, true.kv_tokens)
    assert fitted.decode_s > 3 * true.decode_s
    repaired = second.without_delay(fitted)
    assert repaired.decode_s == pytest.approx(true.decode_s, rel=0.03)
    assert repaired.decode_context_s == pytest.approx(true.decode_context_s, rel=0.05)


def test_the_quick_verdict_judges_only_the_repair():
    rows = [{**row, "predicted_p95_s": {**row["predicted_p95_s"], "quick": 1.1}} for row in cells(1.3)]
    result = second.verdict(rows, second.QUICK_LIMITS)
    assert result["quick"]["verdict"] == "PASS" and "verdict" not in result["short"] and "verdict" not in result["frozen"]
