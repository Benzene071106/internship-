"""Exercise the real monitoring path using loopback services and mock backend, CPU."""
import argparse
import asyncio
from contextlib import AsyncExitStack
from datetime import datetime
from dataclasses import replace
import json
from pathlib import Path
import shutil
import socket
import sys
from time import time

import aiohttp
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gateway.app import create_app, load_config
from incidents.notify import FileChannel, IncidentBook, Notifier, create_app as notifier_app
from stress.mock_vllm import serve
from monitoring.render_rules import render

SCENARIOS = ("backend-down", "latency", "errors", "hang", "tenant-flood", "exporter-down")
# Faults detected by the production availability rules, unchanged (expression, window and "for").
AVAILABILITY = {rule["alert"]: rule for rule in yaml.safe_load(
    (ROOT / "monitoring/rules/availability.yml").read_text(encoding="utf-8"))["groups"][0]["rules"]}
PRODUCTION_ALERTS = {"backend-down": ("GatewayServerErrors", "GatewayStalled"),
                     "errors": ("GatewayServerErrors", "GatewayStalled"),
                     "hang": ("GatewayStalled", "GatewayServerErrors")}
PRODUCTION_TIMEOUT_S = 600  # configs/gateway.yaml; the hang drill uses it so no early 504 hides the stall


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def until(check, timeout=35):
    async with asyncio.timeout(timeout):
        while True:
            result = await check()
            if result:
                return result
            await asyncio.sleep(0.15)


async def process(stack, log, *command):
    with log.open("wb") as stream:
        child = await asyncio.create_subprocess_exec(*map(str, command), stdout=stream, stderr=stream)
    async def stop():
        if child.returncode is None:
            child.terminate()
            try:
                await asyncio.wait_for(child.wait(), 5)
            except TimeoutError:
                child.kill()
                await child.wait()
    stack.push_async_callback(stop)
    return child


def dump(path, data):
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


async def get(client, url):
    try:
        async with client.get(url) as response:
            return await response.read() if response.ok else None
    except (aiohttp.ClientError, TimeoutError):
        return None


async def drill(name, folder, prometheus, alertmanager):
    folder.mkdir(parents=True)
    notifications = folder / "notifications.jsonl"
    book = IncidentBook(postmortems=folder / "postmortems")
    pg, am, upstream_port, export_port = (port() for _ in range(4))
    upstream = f"http://127.0.0.1:{upstream_port}"
    production = name in PRODUCTION_ALERTS
    alert_name = "GatewayTTFTBurn" if name == "latency" else "DrillFault"
    alert_names = PRODUCTION_ALERTS.get(name, (alert_name,))
    gateway_timeout = PRODUCTION_TIMEOUT_S if name == "hang" else 2.8
    detect_timeout, resolve_timeout = (240, 360) if production else (65, 95)
    async with AsyncExitStack() as stack:
        client = await stack.enter_async_context(aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)))
        receiver = await stack.enter_async_context(serve(notifier_app(Notifier([FileChannel(notifications)], book))))
        gateway = await stack.enter_async_context(serve(create_app(replace(
            load_config(ROOT / "configs/gateway.yaml"), upstream_url=upstream, timeout_s=gateway_timeout,
            log_path=folder / "gateway.jsonl"))))
        mock_cmd = [sys.executable, str(ROOT / "stress/mock_vllm.py")]
        exporter = await process(stack, folder / "exporter.log", *mock_cmd, "--port", export_port)

        async def backend(*args):
            child = await process(stack, folder / "backend.log", *mock_cmd, "--port", upstream_port, *args)
            await until(lambda: get(client, upstream + "/health"))
            return child

        healthy = await backend("--latency", "0.3") if name == "tenant-flood" else await backend()
        await until(lambda: get(client, f"http://127.0.0.1:{export_port}/metrics"))
        if production:
            alerts = [dict(AVAILABILITY[n], labels=dict(AVAILABILITY[n]["labels"], scenario=name))
                      for n in alert_names]
        else:
            if alert_name == "GatewayTTFTBurn":
                # Reuse the page expression with a measured bucket suited to the injected 2 s delay.
                alert = render({"targets": {"drill": {"ttft_p95_s": 1.0}}}, 60)["groups"][0]["rules"][0]
            else:
                rules = {
                    "tenant-flood": 'gateway_inflight{group="flood"} >= 8',
                    "exporter-down": 'up{job="exporter"} == 0',
                }
                alert = {"alert": alert_name, "expr": rules[name], "labels": {"severity": "page"}}
            alert["labels"]["scenario"] = name
            alerts = [alert]
        dump(folder / "rules.yml", {"groups": [{"name": "cpu-drill", "rules": alerts}]})
        dump(folder / "alertmanager.yml", {
            "route": {"receiver": "file", "group_wait": "0s", "group_interval": "1s", "repeat_interval": "1h"},
            "receivers": [{"name": "file", "webhook_configs": [{"url": receiver + "/alerts", "send_resolved": True}]}],
        })
        dump(folder / "prometheus.yml", {
            "global": {"scrape_interval": "15s", "evaluation_interval": "15s"},
            "rule_files": [str((folder / "rules.yml").resolve())],
            "alerting": {"alertmanagers": [{"static_configs": [{"targets": [f"127.0.0.1:{am}"]}]}]},
            "scrape_configs": [{"job_name": job, "static_configs": [{"targets": [address]}]}
                               for job, address in (("gateway", gateway.split("//")[1]),
                                                    ("exporter", f"127.0.0.1:{export_port}"))],
        })
        prom_url = f"http://127.0.0.1:{pg}"
        await process(stack, folder / "alertmanager.log", alertmanager, "--cluster.listen-address=",
                      f"--web.listen-address=127.0.0.1:{am}", f"--config.file={folder / 'alertmanager.yml'}",
                      f"--storage.path={folder / 'alertmanager'}")
        server = await process(stack, folder / "prometheus.log", prometheus,
                               f"--web.listen-address=127.0.0.1:{pg}", f"--config.file={folder / 'prometheus.yml'}",
                               f"--storage.tsdb.path={folder / 'prometheus'}")
        # Shared CI runners can take well over 35 s to bring Prometheus up (seen on 15 Dec).
        try:
            await until(lambda: get(client, prom_url + "/-/ready"), timeout=90)
        except TimeoutError:
            log = (folder / "prometheus.log").read_text(encoding="utf-8", errors="replace")
            raise RuntimeError(f"Prometheus was not ready after 90 s (exit code {server.returncode}):\n{log[-3000:]}") from None
        await until(lambda: get(client, f"http://127.0.0.1:{am}/-/ready"), timeout=90)


        # A hung backend holds requests open; clients give up after 30 s, as real ones would.
        request_timeout = aiohttp.ClientTimeout(total=30 if name == "hang" else 4)

        async def request(i, group="drill"):
            start = time()
            try:
                async with client.post(gateway + "/v1/completions", headers={"X-Group": group}, timeout=request_timeout,
                                       json={"prompt": "fixture", "max_tokens": 1, "stress_id": i}) as response:
                    await response.read()
                    return response.status, time() - start
            except (aiohttp.ClientError, TimeoutError):
                return None, time() - start

        async def scraped():
            raw = await get(client, prom_url + "/api/v1/query?query=up")
            return raw and len(json.loads(raw)["data"]["result"]) == 2

        await request(0)
        await until(scraped)
        injected = time()
        replacement = None
        if name == "exporter-down":
            exporter.terminate()
            await exporter.wait()
        elif name != "tenant-flood":
            healthy.terminate()
            await healthy.wait()
            flags = {"latency": ("--latency", "2"), "errors": ("--error-rate", "0.3"), "hang": ("--hang",)}
            if name in flags:
                replacement = await backend(*flags[name])

        async def drive(group="drill", width=8):
            i = 0
            while True:
                await asyncio.gather(*(request(i + j, group) for j in range(width)))
                i += width
                await asyncio.sleep(0.02 if group == "flood" else 0.25)

        async def stop_driver(task):
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        traffic = None
        if name != "exporter-down":
            traffic = asyncio.create_task(drive("flood", 32) if name == "tenant-flood" else drive())
            stack.push_async_callback(stop_driver, traffic)

        fired_names = []

        async def firing():
            raw = await get(client, prom_url + "/api/v1/alerts")
            if raw:
                for alert in json.loads(raw)["data"]["alerts"]:
                    if alert["labels"]["alertname"] in alert_names and alert["state"] == "firing":
                        fired_names.append(alert["labels"]["alertname"])
                        return datetime.fromisoformat(alert["activeAt"].replace("Z", "+00:00")).timestamp()
            return None

        async def notification(tag):
            if notifications.is_file():
                for line in notifications.read_text(encoding="utf-8").splitlines():
                    row = json.loads(line)
                    if row["subject"].startswith(tag):
                        return row
            return None

        evidence = {"scenario": name, "label": "mock backend, CPU", "fault_injected": injected,
                    "rules": "production monitoring/rules/availability.yml" if production else "drill",
                    "alerts": list(alert_names), "expressions": [a["expr"] for a in alerts],
                    "gateway_timeout_s": gateway_timeout, "detection_timeout_s": detect_timeout}
        try:
            fired = await until(firing, timeout=detect_timeout)
        except TimeoutError:
            return {**evidence, "status": "MISSED", "fired_alert": None, "alert_fired": None,
                    "notified": None, "resolved": None, "mttd_s": None, "notify_s": None, "mttr_s": None}
        if traffic:
            await stop_driver(traffic)
        opened = await until(lambda: notification("[INCIDENT OPEN]"))
        if name == "exporter-down":
            await process(stack, folder / "exporter-recovered.log", *mock_cmd, "--port", export_port)
        elif name != "tenant-flood":
            if replacement:
                replacement.terminate()
                await replacement.wait()
            await backend()
        if name != "exporter-down":
            recovery = asyncio.create_task(drive())
            stack.push_async_callback(stop_driver, recovery)
        closed = await until(lambda: notification("[RESOLVED]"), timeout=resolve_timeout)
        resolved = next(row["ts"] for row in closed["incident"]["timeline"] if row["event"] == "resolved")
        return {**evidence, "status": "FIRED", "fired_alert": fired_names[0], "alert_fired": fired,
                "notified": opened["notified_at"], "resolved": resolved,
                "mttd_s": fired - injected, "notify_s": opened["notified_at"] - fired,
                "mttr_s": resolved - injected}


def report(results):
    """Markdown table: every time is measured from fault injection."""
    lines = ["# Drills (mock backend, CPU)", "",
             "All times are seconds after fault injection. **Condition true** is when the alert expression first "
             "held (Prometheus `activeAt`); **paged** is when the incident notification was delivered, which includes "
             "the rule's `for` hold; **resolved** is incident resolution.", "",
             "Scrape and evaluation intervals are both **15 s**. Backend-down, errors and hang are detected by the "
             "**production** rules in `monitoring/rules/availability.yml`, unchanged (2 min windows, `for: 1m`); "
             "the hang drill runs the gateway with its production 600 s timeout and 30 s client timeouts. "
             "Latency uses the TTFT burn page expression with drill-scaled 60 s / 30 s windows and no `for`; "
             "tenant-flood and exporter-down use drill rules without `for`. A drill that does not fire within its "
             "detection timeout is MISSED.", "",
             "| Fault | Rules | Result | Alert | Condition true | Paged | Resolved |", "|---|---|---|---|---:|---:|---:|"]
    for row in results:
        times = [row["alert_fired"], row["notified"], row["resolved"]]
        cells = ["—" if t is None else f"{t - row['fault_injected']:.1f}" for t in times]
        lines.append(f"| {row['scenario']} | {row['rules'].split()[0]} | {row['status']} | "
                     f"{row.get('fired_alert') or '—'} | " + " | ".join(cells) + " |")
    return lines


async def run(args):
    results = []
    args.out.mkdir(parents=True, exist_ok=True)
    for name in (args.only or SCENARIOS[:args.drills]):
        # An explicit latency on the otherwise healthy mock makes the flood observable.
        results.append(await drill(name, args.out / name, args.prometheus, args.alertmanager))
        (args.out / "results.json").write_text(json.dumps({"label": "mock backend, CPU", "scrape_interval_s": 15, "evaluation_interval_s": 15, "drills": results},
                                                        indent=2) + "\n", encoding="utf-8")
        lines = report(results)
        (args.out / "results.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--drills", choices=range(1, 7), type=int, default=6)
    parser.add_argument("--only", nargs="+", choices=SCENARIOS, help="run just these scenarios")
    parser.add_argument("--out", default=ROOT / "out/drills", type=Path)
    parser.add_argument("--prometheus", default=shutil.which("prometheus"))
    parser.add_argument("--alertmanager", default=shutil.which("alertmanager"))
    args = parser.parse_args()
    if not args.prometheus or not args.alertmanager:
        parser.error("Prometheus and Alertmanager binaries are required")
    asyncio.run(run(args))
