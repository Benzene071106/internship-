"""Verify real loopback deliveries survive the offline telemetry handoff."""
import asyncio
from contextlib import closing
import json
from pathlib import Path
import subprocess
import sys

import aiohttp
from aiohttp import web
import pytest

pytest.importorskip("pyarrow")
pytest.importorskip("duckdb")

from monitoring.incidents import Store, create_app
from recorder.__main__ import connect, ingest


def write_jsonl(path, *rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def test_webhook_receipts_join_incident_evidence_to_replay_and_metrics(tmp_path):
    database = tmp_path / "incidents.db"
    labels = {"alertname": "GatewayTTFT", "topology": "synthetic", "group": "team",
              "trace_id": "fit-0", "service": "gateway"}
    firing = {"status": "firing", "startsAt": "1970-01-01T00:02:00Z", "labels": labels}
    host = {"status": "firing", "startsAt": "1970-01-01T00:02:00Z",
            "labels": {"alertname": "GpuHot", "topology": "synthetic", "service": "nvml"}}

    async def deliver():
        times = iter((125, 125, 130, 131))
        runner = web.AppRunner(create_app(Store(database, grace_s=10), clock=lambda: next(times)))
        await runner.setup()
        try:
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            url = f"http://127.0.0.1:{runner.addresses[0][1]}/alerts"
            async with aiohttp.ClientSession() as client:
                resolved = [{**alert, "status": "resolved", "endsAt": "1970-01-01T00:02:10Z"}
                            for alert in (firing, host)]
                for expected, payload in enumerate(([firing, host], [firing, host], resolved), 1):
                    async with client.post(url, json={"alerts": payload}) as response:
                        assert response.status == 202
                        assert await response.json() == {"receipt_id": expected}
                async with client.post(url, json={"alerts": [{}]}) as response:
                    assert response.status == 400
        finally:
            await runner.cleanup()

    asyncio.run(deliver())
    draft = Store(database, grace_s=10).draft(1, 140)
    assert draft["state"] == "resolved"
    firings = [entry for entry in draft["timeline"] if entry["event"] == "alert_firing"]
    assert [entry["receipt"] for entry in firings] == [1, 1]
    assert [entry["receipt"] for entry in draft["timeline"] if entry["event"] == "alert_resolved"] == [3, 3]

    cwd = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-m", "monitoring.incidents", "--db", str(database),
         "export-alerts", "--with-receipt-id"],
        capture_output=True, encoding="utf-8", cwd=cwd, check=True,
    )
    alerts = tmp_path / "alerts.jsonl"
    alerts.write_text(result.stdout + '{"received_ts":', encoding="utf-8")
    out = tmp_path / "parquet"
    assert ingest(out, "alerts", "mock", alerts, batch_size=1) == {
        "inserted": 3, "duplicates": 0, "skipped": 1}
    assert ingest(out, "alerts", "mock", alerts) == {
        "inserted": 0, "duplicates": 3, "skipped": 1}

    events = write_jsonl(tmp_path / "events.jsonl", {"type": "replay_start", "ts": 120})
    traces = write_jsonl(tmp_path / "requests.jsonl", {"trace_id": "fit-0", "group": "team", "sent_s": 1})
    gateway = write_jsonl(tmp_path / "gateway.jsonl", {"trace_id": "fit-0", "group": "team",
                                                     "ts_start": 121.1, "ttft_s": 0.5})
    metrics = tmp_path / "host.json"
    metrics.write_text(json.dumps({"status": "success", "data": {"resultType": "matrix", "result": [
        {"metric": {"__name__": "gpu_util", "service": "nvml"}, "values": [[124, "75"]]}
    ]}}), encoding="utf-8")
    ingest(out, "replay", "mock", traces, events=events)
    ingest(out, "gateway", "mock", gateway)
    ingest(out, "gateway", "other-run", gateway)
    ingest(out, "host", "mock", metrics)

    with closing(connect(out)) as db:
        assert db.execute("SELECT receipt_id FROM alert_receipts ORDER BY receipt_id").fetchall() == [
            (1,), (2,), (3,)]
        trace = db.execute("""
            SELECT a.trace_id, a."group", t.replay_rows, t.gateway_rows
            FROM alert_signals a JOIN trace_links t USING(run_id, trace_id)
            WHERE a.receipt_id = ?
        """, [firings[0]["receipt"]]).fetchall()
        assert trace == [("fit-0", "team", 1, 1)]
        context = db.execute("""
            SELECT a.topology, a.trace_id, m.metric, m.mean_sample
            FROM alert_signals a JOIN metric_minutes m USING(run_id, service)
            WHERE a.receipt_id = ? AND floor(a.ts / 60) * 60 = m.minute_ts
        """, [firings[1]["receipt"]]).fetchall()
        assert context == [("synthetic", None, "gpu_util", 75.0)]


def test_legacy_alert_export_without_ids_remains_readable(tmp_path):
    source = write_jsonl(tmp_path / "alerts.jsonl", {"received_ts": 120, "payload": {"alerts": []}},
                         {"received_ts": 120, "receipt_id": True, "payload": {"alerts": []}})
    out = tmp_path / "out"
    assert ingest(out, "alerts", "legacy", source) == {"inserted": 1, "duplicates": 0, "skipped": 1}
    with closing(connect(out)) as db:
        assert db.execute("SELECT receipt_id FROM alert_receipts").fetchall() == [(None,)]
        assert db.execute("SELECT count(*) FROM alert_signals").fetchone() == (0,)
