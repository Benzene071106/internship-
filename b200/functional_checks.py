"""Low-load loopback checks supervised by the functional Night Queue."""
import asyncio
import csv
from heapq import nsmallest
from dataclasses import replace
import json
import math
import os
from pathlib import Path
import sys
from time import monotonic, perf_counter, time

import aiohttp
from aiohttp import web
import yaml

from b200.functional_mode import JOBS, MARKERS, trace_path
from b200.loadtest import parse_metrics, read_completion_stream, scalar
from gateway.app import create_app, load_config
from replay.driver import MODEL, Prompts
from replay.plan import Arrival
from twinpipe.burstgpt import load

ROOT = Path(__file__).resolve().parents[1]
GATEWAY = "http://127.0.0.1:8001"
COMPRESSION = 2
MAX_REQUESTS = 16


def require(condition, message):
    if not condition:
        raise ValueError(message)


def save_check(out, name, passed, **data):
    path = out / f"{name}_summary.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(dict(MARKERS, passed=passed, **data), indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def collect_checks(out):
    checks = {}
    for name in JOBS:
        path = out / f"{name}_summary.json"
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            checks[name] = (data["passed"], path.name, data.get("reason", ""))
    return checks


def select_arrivals():
    config = yaml.safe_load((ROOT / "configs/burstgpt_split.yaml").read_text(encoding="utf-8"))
    rows, _ = load(trace_path(ROOT), config, part="fit")
    selected = nsmallest(MAX_REQUESTS, (row for row in rows
                                       if row.request_tokens > 0 and row.response_tokens > 1),
                         key=lambda row: row.timestamp)
    require(selected, "No usable requests in the verified BurstGPT fit partition")
    start = selected[0].timestamp
    selected = [row for row in selected if row.timestamp < start + 120]
    return [Arrival(index, (row.timestamp - start) / COMPRESSION, row) for index, row in enumerate(selected)]


async def completion(client, base, trace, group, prompt, tokens, *, expect=200, routed=False):
    now = perf_counter()
    headers = {"X-Trace-Id": trace, "X-Group": group}
    body = dict(model=MODEL, prompt=prompt, max_tokens=tokens, min_tokens=tokens, ignore_eos=True,
                stream=True, stream_options={"include_usage": True}, temperature=0)
    async with client.post(base + "/v1/completions", headers=headers, json=body, allow_redirects=False) as response:
        require(response.status == expect, f"{trace}: expected HTTP {expect}, received {response.status}")
        if routed:
            require(response.headers.get("X-Trace-Id") == trace, f"{trace}: missing or altered trace header")
        if expect != 200:
            payload = await response.json()
            require(payload.get("error", {}).get("message") == "Group in-flight limit reached",
                    "HTTP 429 did not originate from the gateway group policy")
            return {}
        tokens, ttft, itl, chunks = await read_completion_stream(response.content, now)
        require(tokens and chunks and ttft is not None, f"{trace}: incomplete streamed completion")
        return {"trace_id": trace, "group": group, "ttft_s": ttft, "itl_s": itl, "output_tokens": tokens}


async def metrics(client):
    async with client.get(GATEWAY + "/metrics") as response:
        response.raise_for_status()
        return await response.text()


def gateway_rows(out):
    return [json.loads(line) for line in (out / "gateway_requests.jsonl").read_text(encoding="utf-8").splitlines()]


async def run_replay(client, out, arrivals):
    prompts = Prompts(arrivals, seed=7)
    start = monotonic()
    next_request = start
    rows = []
    with (out / "requests.csv").open("x", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=["trace_id", "group", "ttft_s", "itl_s",
                                                 "output_tokens", "recorded_at", *MARKERS])
        writer.writeheader()
        for item in arrivals:
            await asyncio.sleep(max(0, max(next_request, start + item.scheduled_s) - monotonic()))
            next_request = monotonic() + 0.25
            row = await completion(client, GATEWAY, f"functional-replay-{item.index}", item.row.group,
                                   prompts.build(item), item.row.response_tokens, routed=True)
            row.update(MARKERS, recorded_at=time())
            writer.writerow(dict(row, measurements_valid="false"))
            file.flush()
            rows.append(row)
    return rows


def reconcile(out, rows, before, after):
    import duckdb

    trace_ids = {row["trace_id"] for row in rows}
    gateway = [row for row in gateway_rows(out) if row["trace_id"].startswith("functional-replay-")]
    require(len(rows) == len(trace_ids) == len(gateway) == after - before,
            "Replay, gateway metric, and gateway row counts differ")
    require(all(row["status"] == "ok" for row in gateway), "Gateway logged an unsuccessful replay request")
    for records, key in ((rows, "recorded_at"), (gateway, "ts_start")):
        require(all(a[key] < b[key] for a, b in zip(records, records[1:])), f"{key} did not increase")
    with duckdb.connect() as database:
        database.execute("CREATE TABLE gateway (trace_id VARCHAR, grp VARCHAR)")
        database.executemany("INSERT INTO gateway VALUES (?, ?)",
                             [(row["trace_id"], row["group"]) for row in gateway])
        database.execute("CREATE TABLE replay AS SELECT * FROM read_csv_auto(?, header=true)",
                         [str(out / "requests.csv")])
        joined, distinct = database.execute(
            'SELECT count(*), count(DISTINCT r.trace_id) FROM replay r JOIN gateway g '
            'ON r.trace_id = g.trace_id AND r."group" = g.grp'
        ).fetchone()
        require(joined == distinct == len(rows), "DuckDB trace ID/group join is not one-to-one")
        path = str(out / "requests.parquet")
        database.execute("COPY replay TO '" + path.replace("'", "''") + "' (FORMAT PARQUET)")
        require(database.execute("SELECT count(*) FROM read_parquet(?)", [path]).fetchone()[0] == len(rows),
                "Parquet row count differs")
    return {"rows": len(rows), "joined": joined, "parquet": "requests.parquet"}


async def json_get(client, base, path, **params):
    async with client.get(base + path, params=params, allow_redirects=False) as response:
        response.raise_for_status()
        return await response.json()


async def monitor(client, expected_requests, since):
    prometheus, alertmanager = "http://127.0.0.1:9090", "http://127.0.0.1:9093"
    deadline = monotonic() + 45
    while monotonic() < deadline:
        try:
            samples = await json_get(client, prometheus, "/api/v1/query",
                                     query='gateway_requests_total{instance="127.0.0.1:8001"}')
            marks = await json_get(client, prometheus, "/api/v1/query",
                                   query='timestamp(gateway_requests_total{instance="127.0.0.1:8001"})')
            watchdog = await json_get(client, prometheus, "/api/v1/alerts")
            delivered = await json_get(client, alertmanager, "/api/v2/alerts")
            fresh = marks["data"]["result"]
            sent = {tuple(sorted(alert["labels"].items())) for alert in watchdog["data"]["alerts"]
                    if alert["state"] == "firing" and alert["labels"]["alertname"] == "Watchdog"}
            received = [alert for alert in delivered if tuple(sorted(alert["labels"].items())) in sent
                        and alert["status"]["state"] == "active"]
            if (fresh and min(float(m["value"][1]) for m in fresh) >= since
                    and sum(float(m["value"][1]) for m in samples["data"]["result"]) == expected_requests
                    and received):
                return {"scraped_requests": expected_requests, "watchdog_alerts": len(received)}
        except (aiohttp.ClientError, TimeoutError):
            pass
        await asyncio.sleep(2)
    raise ValueError("Prometheus did not scrape the current gateway counter or Alertmanager did not receive Watchdog")


async def checks(base, out):
    current = JOBS[0]
    runner = None
    auth = {"Authorization": "Bearer " + os.environ["OPS_API_KEY"]} if os.environ.get("OPS_API_KEY") else {}
    try:
        async with aiohttp.ClientSession(headers=auth, timeout=aiohttp.ClientTimeout(total=30)) as client:
            direct = await completion(client, base, "direct-smoke", "smoke", "Functional test.", 8)
            save_check(out, current, True, streamed_tokens=direct["output_tokens"])
            current = JOBS[1]
            config = load_config(ROOT / "configs/gateway.yaml")
            config = replace(config, upstream_url=base, log_path=out / "gateway_requests.jsonl",
                             group_limits={"functional-denied": 0, "functional-allowed": 1})
            runner = web.AppRunner(create_app(config))
            await runner.setup()
            await web.TCPSite(runner, "127.0.0.1", 8001).start()
            await completion(client, GATEWAY, "limit-smoke", "functional-denied", "Test.", 4,
                             expect=429, routed=True)
            await asyncio.sleep(0.25)
            await completion(client, GATEWAY, "gateway-smoke", "functional-allowed", "Test.", 4, routed=True)
            raw = await metrics(client)
            before = scalar(parse_metrics(raw), ["gateway_requests_total"])
            require(math.isfinite(before) and before == 2, "Gateway metric did not count both smoke requests")
            save_check(out, current, True, evidence="gateway_requests.jsonl", group_limit_status=429)
            current = JOBS[2]
            arrivals = select_arrivals()
            rows = await run_replay(client, out, arrivals)
            since = time()
            save_check(out, current, True, evidence="requests.csv", requests=len(rows), compression=COMPRESSION)
            current = JOBS[3]
            raw = await metrics(client)
            (out / "gateway_metrics.txt").write_text(raw, encoding="utf-8")
            after = scalar(parse_metrics(raw), ["gateway_requests_total"])
            save_check(out, current, True, **reconcile(out, rows, before, after))
            current = JOBS[4]
            save_check(out, current, True, **await monitor(client, int(after), since))
            return 0
    except Exception as exc:
        save_check(out, current, False, reason=f"{type(exc).__name__}: {exc}")
        return 1
    finally:
        if runner is not None:
            await runner.cleanup()


if __name__ == "__main__":
    base, out = sys.argv[1], Path(sys.argv[2])
    require(os.environ.get("FUNCTIONAL") == "1" and out.name.startswith("functional-")
            and base.startswith("http://127.0.0.1:") and base.rsplit(":", 1)[1].isdecimal(),
            "Run functional checks through the local functional queue")
    raise SystemExit(asyncio.run(checks(base, out)))
