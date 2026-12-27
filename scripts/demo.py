"""Run the Track 5 reviewer demo from a full source checkout."""
from argparse import ArgumentParser
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import mkdtemp

ROOT = Path(__file__).resolve().parents[1]
PINNED_SWEEP = "13158109e3cef666a2817c5668676605a99ae36c"
sys.path.insert(0, str(ROOT))


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def command(out, filename, *args):
    log = out / filename
    env = dict(os.environ, PYTHONUTF8="1")
    with log.open("w", encoding="utf-8") as file:
        result = subprocess.run([sys.executable, *args], cwd=ROOT, stdout=file, stderr=subprocess.STDOUT, env=env)
    if result.returncode:
        print(log.read_text(encoding="utf-8", errors="replace")[-6000:], file=sys.stderr)  # CI does not keep the file.
        raise RuntimeError(f"exit {result.returncode}; see {log}")
    return log


def test_suite(out):
    path = command(out, "pytest.txt", "-m", "pytest", "-q")
    lines = path.read_text(encoding="utf-8").splitlines()
    summary = next((line for line in reversed(lines) if "passed" in line), "")
    return f"{summary} | {path}"


def preflight(out):
    from twinloop.audit import SQLiteAuditStore
    from twinloop.f2_preflight import evaluate
    from twinloop.mechanism import Mechanism

    serving = {"gpu_name": "B200", "model": "Qwen/Qwen3-32B-FP8", "vllm_version": "0.11.1",
               "flags": {}, "max_num_batched_tokens": 8192, "max_model_len": 4096, "gpu_memory_utilization": 0.85}
    mechanism = Mechanism.from_config(serving)
    store = SQLiteAuditStore(out / "audit.sqlite")
    results = {}
    for name, shape, concurrency in (("in-range", [256, 512], 64), ("kv-wall", [2048, 64], 256),
                                      ("unknown-shape", [384, 96], 64)):
        change = {"shape": shape, "concurrency": concurrency, "group": "ChatGPT-API log", "serving": serving}
        write_json(out / f"change-{name}.json", change)
        results[name] = evaluate(change, mechanism=mechanism, slo_path=ROOT / "configs/slos.yaml",
                                 gate_path=ROOT / "configs/f1_gate_state.json",
                                 lock_path=ROOT / "configs/f1_deployment_lock.json", audit=store)
    write_json(out / "f2.json", results)
    write_json(out / "audit.json", [record.payload for record in store.query()])
    if (results["in-range"]["prediction"]["ttft_p95_s"] is None
            or results["in-range"]["prediction"]["throughput_tok_s"] is None
            or results["kv-wall"]["verdict"] != "RISKY" or results["unknown-shape"]["verdict"] != "UNKNOWN"):
        raise RuntimeError(f"F2 dependencies or fixture verdicts did not load; see {out / 'f2.json'}")
    return ", ".join(f"{name}={result['verdict']}" for name, result in results.items()) + (
        f" | {out / 'f2.json'}, {out / 'audit.json'}, {out / 'audit.sqlite'}")


def blame(out):
    from twinloop.f3_blame import explain_replay
    from twinpipe.contracts import CurveFit, Mechanism, ShapeCurves, TrafficMeta, TrafficRequest
    from twinpipe.outcomes import SLOs

    curves = {key: CurveFit(metric=key, concurrency=[1, 4], values=data) for key, data in {
        "ttft_p50_s": [0.3, 0.7], "ttft_p95_s": [0.4, 0.9], "itl_p50_s": [0.01, 0.02],
        "itl_p95_s": [0.012, 0.023]}.items()}
    shape = ShapeCurves(shape="p256_o64", prompt_tokens=256, max_tokens=64, curves=curves, max_measured_concurrency=4)
    mechanism = Mechanism(mechanism_id="synthetic-demo", created_at="2026-12-12T00:00:00Z",
                          shapes=[shape], fit_error_mape=0)
    groups = {"ChatGPT-API log": 0.2, "GPT-4-API log": 0.2}
    rows = [TrafficRequest(req_id=f"fixture-{i}", ts=0.02 * i, tenant=group, workload="", prompt_tokens=256,
                           max_tokens=64) for i, group in enumerate(groups)]
    meta = TrafficMeta(name="synthetic-demo", duration_s=1, source="synthetic", n_requests=len(rows))
    record = explain_replay(mechanism, meta, rows, SLOs(targets=groups))
    path = out / "f3.json"
    write_json(path, record)
    return f"{record['status']} / {record['confidence']} (synthetic) | {path}"


def spatial(out):
    path = out / "spatial"
    command(out, "spatial.log", "-m", "analysis.spatial", "--ref", PINNED_SWEEP, "--out", str(path))
    return f"Historical shared-GPU input | {path / 'heatmap.png'}, {path / 'spatial.json'}"


def forecast(out):
    from twin.f4_trend import backtest_rolling_origin, build_trend_payload, generate_synthetic_burstgpt_series

    series = generate_synthetic_burstgpt_series(ramp_rate_s_per_s=0.015)
    result = build_trend_payload(series)
    result.update(data_source="synthetic", backtest=backtest_rolling_origin(series))
    path = out / "f4.json"
    write_json(path, result)
    return f"{result['trend']['confidence']} (synthetic) | {path}"


def replay(out):
    fixture = out / "synthetic_replay"
    fixture.mkdir()
    epoch = 1760000000
    events = [{"type": "replay_start", "ts": epoch, "details": {"part": "fit", "compression": 60}},
              {"type": "replay_stop", "ts": epoch + 60}]
    requests, gateway = [], []
    for i in range(6):
        t = i * 10 + 1
        trace, group = f"fit-{i}", "ChatGPT-API log"
        requests.append({"trace_id": trace, "group": group, "sent_s": t, "e2e_s": 5,
                         "prompt_tokens": 256, "requested_output_tokens": 64, "status": "ok"})
        gateway.append({"trace_id": trace, "group": group, "ts_start": epoch + t, "e2e_s": 5,
                        "ttft_s": 4, "itl_mean_s": 0.016, "status": "ok", "probe": "0"})
    for name, rows in (("events.jsonl", events), ("requests.jsonl", requests), ("gateway.jsonl", gateway)):
        (fixture / name).write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    signals, metrics = out / "signals.jsonl", out / "metrics.jsonl"
    common = ("--run", str(fixture), "--gateway-log", str(fixture / "gateway.jsonl"))
    command(out, "signals.log", "-m", "live.signals", *common, "--out", str(signals))
    command(out, "replay.log", "-m", "live.replay_stream", *common,
            "--signals", str(signals), "--instant", "--out", str(metrics))
    with metrics.open(encoding="utf-8") as file:
        rows = [json.loads(line) for line in file]
    if len(rows) != 6 or any(row["source"] != "replay" for row in rows):
        raise RuntimeError("Demo playback must produce six labelled frames")
    return f"6 playback frames (synthetic fixture) | {metrics}, {signals}, {fixture}"


STEPS = (("Tests", test_suite), ("F2 preflight", preflight), ("F3 attribution", blame),
         ("Spatial map", spatial), ("F4 forecast", forecast), ("Replay", replay))


def run(out, steps=STEPS):
    out.mkdir(parents=True, exist_ok=True)
    artifacts = Path(mkdtemp(prefix="run-", dir=out)).resolve()
    lines = ["# Track 5 reviewer demo", "", f"Artifacts in {artifacts}", ""]
    failed = False
    for name, step in steps:
        try:
            detail = step(artifacts)
        except Exception as exc:
            failed = True
            lines.append(f"- FAIL | {name} | {exc}")
        else:
            lines.append(f"- OK | {name} | {detail}")
    summary = "\n".join(lines) + "\n"
    (artifacts / "summary.md").write_text(summary, encoding="utf-8")
    (out / "summary.md").write_text(summary, encoding="utf-8")
    print(summary, end="")
    return int(failed)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "out/demo")
    args = parser.parse_args()
    raise SystemExit(run(args.out.resolve()))


if __name__ == "__main__":
    main()
