"""Offline, restartable ingestion of copied service logs and Prometheus exports."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
import csv
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq


SOURCES = {"gateway": "logs", "replay": "traces", "events": "logs", "alerts": "logs",
           "prometheus": "metrics", "host": "host"}
DATASETS = tuple(sorted(set(SOURCES.values())))
SCHEMA = pa.schema([
    ("record_id", pa.string()), ("run_id", pa.string()), ("source", pa.string()),
    ("ts", pa.float64()), ("service", pa.string()), ("group", pa.string()),
    ("trace_id", pa.string()), ("labels", pa.string()), ("metric", pa.string()),
    ("value", pa.float64()), ("payload", pa.string()),
])


def json_text(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)


def finite(value):
    if isinstance(value, bool):
        raise ValueError("boolean is not a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("nonfinite number")
    return number


def optional_text(value):
    if value is not None and not isinstance(value, str):
        raise ValueError("expected text")
    return value or None


def utc_hour(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d-%H")


def json_lines(path):
    with path.open("rb") as file:
        for line in file:
            if line.strip():
                try:
                    yield json.loads(line)
                except (UnicodeError, ValueError):
                    yield None


def replay_origin(path):
    if path is None:
        raise ValueError("replay input requires --replay-events")
    origins = []
    for row in json_lines(path):
        if isinstance(row, dict) and row.get("type") == "replay_start":
            try:
                origin = finite(row.get("ts"))
                utc_hour(origin)
            except (TypeError, ValueError, OverflowError, OSError) as exc:
                raise ValueError("replay_start timestamp is invalid") from exc
            origins.append(origin)
    if len(origins) != 1:
        raise ValueError("replay events must contain exactly one replay_start timestamp")
    return origins[0]


def normalize(kind, raw, run_id, origin):
    labels, metric, value, trace = {}, None, None, None
    if kind in ("prometheus", "host"):
        labels, sample = raw
        ts, value = map(finite, sample)
        metric = optional_text(labels.get("__name__"))
        if not metric:
            raise ValueError("sample missing metric name")
        service = labels.get("service") or labels.get("job") or kind
        group = labels.get("group")
        # Prometheus series are aggregate evidence even if a label resembles an ID.
        payload = None
    elif kind == "alerts":
        if not isinstance(raw, dict) or not isinstance(raw.get("payload"), dict):
            raise ValueError("expected an Alertmanager receipt envelope")
        if not isinstance(raw["payload"].get("alerts"), list):
            raise ValueError("receipt missing its alerts list")
        if "receipt_id" in raw:
            receipt = raw["receipt_id"]
            if type(receipt) is not int or not 0 < receipt < 2**63:
                raise ValueError("receipt ID must be a positive SQLite integer")
        service, group = "alertmanager", None
        ts = finite(raw.get("received_ts"))
        payload = json_text(raw)
    else:
        if not isinstance(raw, dict):
            raise ValueError("expected an object")
        payload = json_text(raw)
        service = "replay" if kind == "events" else kind
        group = optional_text(raw.get("group"))
        trace = optional_text(raw.get("trace_id"))
        if kind == "replay":
            sent = raw.get("sent_s")
            ts = origin + finite(raw.get("scheduled_s") if sent is None else sent)
        else:
            ts = finite(raw.get("ts_start") if kind == "gateway" else raw.get("ts"))
        for key in ("probe", "status", "model", "type"):
            label = raw.get(key)
            if isinstance(label, str):
                labels[key] = label
    hour = utc_hour(ts)
    row = dict(run_id=run_id, source=kind, ts=ts, service=service, group=group,
               trace_id=trace, labels=json_text(labels), metric=metric, value=value, payload=payload)
    row["record_id"] = sha256(json_text(row).encode("utf-8")).hexdigest()
    return hour, row


def samples(path):
    # Accept a complete Prometheus HTTP API response from query or query_range.
    with path.open(encoding="utf-8") as file:
        response = json.load(file)
    data = response.get("data") if isinstance(response, dict) else None
    if not isinstance(data, dict) or response.get("status") != "success":
        raise ValueError("expected successful Prometheus query export")
    kind = data.get("resultType")
    if kind not in ("matrix", "vector") or not isinstance(data.get("result"), list):
        raise ValueError("expected a Prometheus matrix or vector")
    for series in data["result"]:
        labels = series.get("metric") if isinstance(series, dict) else None
        if not isinstance(labels, dict) or any(not isinstance(v, str) for v in labels.values()):
            yield None
            continue
        values = series.get("values") if kind == "matrix" else [series.get("value")]
        if not isinstance(values, list):
            yield None
            continue
        for sample in values:
            yield (labels, sample) if isinstance(sample, list) and len(sample) == 2 else None


@contextmanager
def writer(root):
    root.mkdir(parents=True, exist_ok=True)
    # A SQLite write transaction serializes read/merge/replace across processes.
    # An exited process releases its lock automatically.
    with closing(sqlite3.connect(root / "writer.sqlite3", timeout=5)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        yield


def merge_partition(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    merged = {}
    if path.exists():
        merged.update((row["record_id"], row) for row in pq.ParquetFile(path).read().to_pylist())
    previous = len(merged)
    for row in rows:
        merged[row["record_id"]] = row
    inserted = len(merged) - previous
    if not inserted:
        return 0
    fd, name = tempfile.mkstemp(suffix=".tmp", dir=path.parent)
    os.close(fd)
    tmp = Path(name)
    try:
        pq.write_table(pa.Table.from_pylist(list(merged.values()), schema=SCHEMA), tmp, compression="zstd")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    return inserted


def ingest(root, kind, run_id, path, *, events=None, batch_size=10_000):
    if kind not in SOURCES:
        raise ValueError("unknown source")
    if not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", run_id):
        raise ValueError("run ID must use 1–80 letters, digits, underscores or hyphens")
    if type(batch_size) is not int or batch_size < 1:
        raise ValueError("batch size must be a positive integer")
    origin = replay_origin(events) if kind == "replay" else None
    stats = Counter(inserted=0, duplicates=0, skipped=0)
    records = samples(path) if kind in ("prometheus", "host") else json_lines(path)
    batches = defaultdict(list)

    def flush():
        for hour, rows in batches.items():
            partition = root / SOURCES[kind] / f"run={run_id}" / f"hour={hour}" / "part.parquet"
            inserted = merge_partition(partition, rows)
            stats["inserted"] += inserted
            stats["duplicates"] += len(rows) - inserted
        batches.clear()

    with writer(root):
        pending = 0
        for raw in records:
            try:
                hour, row = normalize(kind, raw, run_id, origin)
            except (TypeError, ValueError, OverflowError, OSError):
                stats["skipped"] += 1
                continue
            batches[hour].append(row)
            pending += 1
            if pending == batch_size:
                flush()
                pending = 0
        flush()
    return dict(stats)


def connect(root):
    db = duckdb.connect(":memory:")
    try:
        for name in DATASETS:
            paths = sorted(str(p) for p in (root / name).glob("run=*/hour=*/part.parquet"))
            relation = (db.read_parquet(paths, hive_partitioning=False) if paths
                        else db.from_arrow(pa.Table.from_pylist([], schema=SCHEMA)))
            relation.create_view(name)
        # Conflicting rows stay visible in the source views. Correlation
        # reports the counts rather than selecting an arbitrary duplicate.
        db.execute("""
            CREATE VIEW trace_links AS
            WITH r AS (
              SELECT run_id, trace_id, count(*) replay_rows,
                     CASE WHEN count(*) = 1 THEN min(ts) END replay_ts,
                     CASE WHEN count(*) = 1 THEN min(payload) END replay_payload
              FROM traces WHERE trace_id IS NOT NULL GROUP BY run_id, trace_id
            ), g AS (
              SELECT run_id, trace_id, count(*) gateway_rows,
                     CASE WHEN count(*) = 1 THEN min(ts) END gateway_ts,
                     CASE WHEN count(*) = 1 THEN min(payload) END gateway_payload
              FROM logs WHERE source = 'gateway' AND trace_id IS NOT NULL
              GROUP BY run_id, trace_id
            )
            SELECT run_id, trace_id, coalesce(replay_rows, 0) replay_rows,
                   coalesce(gateway_rows, 0) gateway_rows, replay_ts, gateway_ts,
                   replay_payload, gateway_payload
            FROM r FULL OUTER JOIN g USING (run_id, trace_id)
        """)
        db.execute("""
            CREATE VIEW metric_minutes AS
            SELECT run_id, source, service, "group", metric, labels,
                   floor(ts / 60)::BIGINT * 60 AS minute_ts,
                   count(*) AS samples, avg(value) AS mean_sample
            FROM (SELECT * FROM metrics UNION ALL SELECT * FROM host) AS telemetry
            GROUP BY ALL
        """)
        db.execute("""
            CREATE VIEW alert_receipts AS
            SELECT run_id, ts, record_id,
                   json_extract_string(payload, '$.receipt_id')::BIGINT AS receipt_id,
                   json_extract(payload, '$.payload') AS webhook
            FROM logs WHERE source = 'alerts'
        """)
        db.execute("""
            CREATE VIEW alert_signals AS
            SELECT r.run_id, r.ts, r.receipt_id, r.record_id,
                   json_extract_string(a.value, '$.labels.alertname') AS alert_name,
                   json_extract_string(a.value, '$.status') AS status,
                   nullif(json_extract_string(a.value, '$.labels.topology'), '') AS topology,
                   nullif(json_extract_string(a.value, '$.labels.service'), '') AS service,
                   nullif(json_extract_string(a.value, '$.labels.group'), '') AS "group",
                   nullif(json_extract_string(a.value, '$.labels.trace_id'), '') AS trace_id
            FROM alert_receipts r, LATERAL json_each(r.webhook, '$.alerts') a
        """)
        return db
    except Exception:
        db.close()
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="analysis output directory")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("ingest")
    add.add_argument("--kind", choices=SOURCES, required=True)
    add.add_argument("--run-id", required=True)
    add.add_argument("--input", type=Path, required=True)
    add.add_argument("--replay-events", type=Path)
    query = sub.add_parser("query", help="run a local DuckDB SQL statement")
    query.add_argument("sql")
    args = parser.parse_args(argv)
    try:
        if args.command == "ingest":
            print(json.dumps(ingest(args.out, args.kind, args.run_id, args.input,
                                    events=args.replay_events)))
        else:
            with closing(connect(args.out)) as db:
                result = db.execute(args.sql)
                output = csv.writer(sys.stdout, lineterminator="\n")
                output.writerow([column[0] for column in result.description])
                while rows := result.fetchmany(4096):
                    output.writerows(rows)
    except (ValueError, OSError, sqlite3.Error, duckdb.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
