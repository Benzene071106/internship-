from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import subprocess
import sys

import pytest

pytest.importorskip("pyarrow")
pytest.importorskip("duckdb")

from recorder import __main__ as recorder


def fixture(tmp_path, name, data):
    file = tmp_path / name
    file.write_text(data, encoding="utf-8")
    return file


def jsonl(*rows):
    return "".join(json.dumps(row) + "\n" for row in rows)


def prometheus(metric, values, **labels):
    return json.dumps({"status": "success", "data": {"resultType": "matrix", "result": [
        {"metric": {"__name__": metric, **labels}, "values": values}
    ]}})


def test_restart_handles_truncated_line_and_preserves_hour_partitions(tmp_path):
    out = tmp_path / "out"
    a = {"ts_start": 3599, "trace_id": "fit-1", "group": "ChatGPT-API log", "status": "ok"}
    b = {"ts_start": 3600, "trace_id": "fit-2"}
    source = fixture(tmp_path, "gateway.jsonl", jsonl(a, a) + json.dumps(b)[:-1])
    first = recorder.ingest(out, "gateway", "run1", source, batch_size=1)
    assert first == {"inserted": 1, "duplicates": 1, "skipped": 1}
    with source.open("a", encoding="utf-8") as file:
        file.write("}\n")
    second = recorder.ingest(out, "gateway", "run1", source)
    assert second == {"inserted": 1, "duplicates": 2, "skipped": 0}
    assert {p.parent.name for p in out.rglob("*.parquet")} == {
        "hour=1970-01-01-00", "hour=1970-01-01-01"}
    with closing(recorder.connect(out)) as db:
        assert db.execute('select trace_id, "group" from logs order by ts').fetchall() == [
            ("fit-1", "ChatGPT-API log"), ("fit-2", None)]


def test_trace_and_metric_joins_are_run_scoped_and_keep_missing_values(tmp_path):
    out = tmp_path / "store's space"
    events = fixture(tmp_path, "events.jsonl", jsonl({"type": "replay_start", "ts": 120}))
    replay = fixture(tmp_path, "requests.jsonl", jsonl(
        {"trace_id": "fit-0", "sent_s": 1, "scheduled_s": 0, "group": "g", "status": "ok"},
        {"trace_id": "fit-1", "sent_s": None, "scheduled_s": 2, "group": "g", "status": "shed"}))
    logs = fixture(tmp_path, "gateway.jsonl", jsonl(
        {"trace_id": "fit-0", "ts_start": 122, "group": "g", "ttft_s": 0.4},
        {"trace_id": None, "ts_start": 122}, {"ts_start": True}))
    metric = fixture(tmp_path, "metric.json", prometheus(
        "requests", [[120, "2"], [130, "6"], [131, "NaN"]],
        job="gateway", group="g", trace_id="fit-0"))
    host = fixture(tmp_path, "host.json", prometheus("gpu_util", [[121, "50"]], job="nvml"))
    recorder.ingest(out, "events", "a", events)
    recorder.ingest(out, "replay", "a", replay, events=events)
    assert recorder.ingest(out, "gateway", "a", logs)["skipped"] == 1
    recorder.ingest(out, "gateway", "b", logs)
    assert recorder.ingest(out, "prometheus", "a", metric) == {
        "inserted": 2, "duplicates": 0, "skipped": 1}
    recorder.ingest(out, "host", "a", host)
    with closing(recorder.connect(out)) as db:
        assert db.execute("""
            SELECT run_id,trace_id,replay_rows,gateway_rows,replay_ts,gateway_ts
            FROM trace_links ORDER BY run_id,trace_id
        """).fetchall() == [("a","fit-0",1,1,121.0,122.0),
                            ("a","fit-1",1,0,122.0,None),
                            ("b","fit-0",0,1,None,122.0)]
        assert db.execute("select count(*) from metrics where trace_id is not null").fetchone() == (0,)
        assert db.execute("""
            SELECT t.trace_id,m.metric,m.samples,m.mean_sample
            FROM traces t JOIN metric_minutes m
              ON t.run_id=m.run_id AND floor(t.ts/60)*60=m.minute_ts
              AND (m."group" IS NULL OR t."group"=m."group")
            WHERE t.trace_id='fit-0' ORDER BY m.metric
        """).fetchall() == [("fit-0","gpu_util",1,50.0), ("fit-0","requests",2,4.0)]


def test_conflicting_gateway_trace_rows_are_not_matched_arbitrarily(tmp_path):
    logs = fixture(tmp_path, "gateway.jsonl", jsonl(
        {"trace_id": "fit-0", "ts_start": 2, "status": "ok"},
        {"trace_id": "fit-0", "ts_start": 2, "status": "error"}))
    recorder.ingest(tmp_path / "out", "gateway", "test", logs)
    with closing(recorder.connect(tmp_path / "out")) as db:
        assert db.execute("select trace_id,gateway_rows,gateway_payload from trace_links").fetchall() == [
            ("fit-0", 2, None)]


def test_failed_write_preserves_previous_partition_and_retry(tmp_path, monkeypatch):
    out = tmp_path / "out"
    first = fixture(tmp_path, "first.jsonl", jsonl({"ts_start": 1, "trace_id": "a"}))
    second = fixture(tmp_path, "second.jsonl", jsonl({"ts_start": 2, "trace_id": "b"}))
    recorder.ingest(out, "gateway", "test", first)
    def interrupted(table, path, **kwargs):
        path.write_bytes(b"incomplete file")
        raise OSError("write interrupted")
    with monkeypatch.context() as ctx:
        ctx.setattr(recorder.pq, "write_table", interrupted)
        with pytest.raises(OSError, match="interrupted"):
            recorder.ingest(out, "gateway", "test", second)
    with closing(recorder.connect(out)) as db:
        assert db.execute("select trace_id from logs").fetchall() == [("a",)]
    assert not list(out.rglob("*.tmp"))
    assert recorder.ingest(out, "gateway", "test", second)["inserted"] == 1


def test_concurrent_restarts_preserve_both_writes(tmp_path):
    out = tmp_path / "out"
    inputs = [fixture(tmp_path, f"{i}.jsonl", jsonl({"ts_start": i, "trace_id": str(i)}))
              for i in (1, 2)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        writes = [pool.submit(recorder.ingest, out, "gateway", "run", file) for file in inputs]
        assert [job.result()["inserted"] for job in writes] == [1, 1]
    with closing(recorder.connect(out)) as db:
        assert db.execute("select trace_id from logs order by ts").fetchall() == [("1",), ("2",)]


def test_cli_ingests_and_queries_through_module_entry(tmp_path):
    source = fixture(tmp_path, "gateway.jsonl", jsonl({"ts_start": 1, "trace_id": "fit-cli-\u0928"}))
    cmd = [sys.executable, "-m", "recorder", "--out", str(tmp_path / "out")]
    cwd = Path(__file__).resolve().parents[1]
    result = subprocess.run([*cmd, "ingest", "--kind", "gateway", "--run-id", "cli",
                             "--input", str(source)], check=True, cwd=cwd, text=True, encoding="utf-8", capture_output=True)
    assert json.loads(result.stdout) == {"inserted": 1, "duplicates": 0, "skipped": 0}
    result = subprocess.run([*cmd, "query", "SELECT trace_id FROM logs"], check=True,
                            cwd=cwd, text=True, encoding="utf-8", capture_output=True)
    assert result.stdout == "trace_id\nfit-cli-\u0928\n"


def test_rejects_unusable_origin_and_run_id_before_writes(tmp_path):
    events = fixture(tmp_path, "events.jsonl", jsonl({"type":"replay_start","ts":None}))
    out = tmp_path / "out"
    with pytest.raises(ValueError, match="replay_start"):
        recorder.ingest(out, "replay", "safe", events, events=events)
    with pytest.raises(ValueError, match="run ID"):
        recorder.ingest(out, "gateway", "../outside", events)
    assert not out.exists()
