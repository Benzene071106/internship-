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
from aiohttp import web
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gateway.app import create_app, load_config
from incidents.notify import FileChannel, IncidentBook, Notifier, create_app as notifier_app
from stress.mock_vllm import serve

SCENARIOS = ("backend-down", "latency", "errors", "hang", "tenant-flood", "exporter-down")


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
    seen = 0
    fault_metric = web.Application()

    async def metrics(_):
        return web.Response(text=f'drill_observed_fault{{scenario="{name}"}} {seen}\n')

    fault_metric.router.add_get("/metrics", metrics)
    notifications = folder / "notifications.jsonl"
    book = IncidentBook(postmortems=folder / "postmortems")
    pg, am, upstream_port, export_port = (port() for _ in range(4))
    upstream = f"http://127.0.0.1:{upstream_port}"
    alert_name = "DrillFault"
    async with AsyncExitStack() as stack:
        client = await stack.enter_async_context(aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)))
        detector = await stack.enter_async_context(serve(fault_metric))
        receiver = await stack.enter_async_context(serve(notifier_app(Notifier([FileChannel(notifications)], book))))
        gateway = await stack.enter_async_context(serve(create_app(replace(
            load_config(ROOT / "configs/gateway.yaml"), upstream_url=upstream, timeout_s=2.8,
            log_path=folder / "gateway.jsonl"))))
        mock_cmd = [sys.executable, str(ROOT / "stress/mock_vllm.py")]
        exporter = await process(stack, folder / "exporter.log", *mock_cmd, "--port", export_port)

        async def backend(*args):
            child = await process(stack, folder / "backend.log", *mock_cmd, "--port", upstream_port, *args)
            await until(lambda: get(client, upstream + "/health"))
            return child

        healthy = await backend("--latency", "0.3") if name == "tenant-flood" else await backend()
        await until(lambda: get(client, f"http://127.0.0.1:{export_port}/metrics"))
        rule = f'drill_observed_fault{{scenario="{name}"}} > 0'
        if name == "exporter-down":
            rule = 'up{job="exporter"} == 0'
        dump(folder / "rules.yml", {"groups": [{"name": "cpu-drill", "interval": "1s", "rules": [
            {"alert": alert_name, "expr": rule, "labels": {"severity": "page", "scenario": name}}
        ]}]})
        dump(folder / "alertmanager.yml", {
            "route": {"receiver": "file", "group_wait": "0s", "group_interval": "1s", "repeat_interval": "1h"},
            "receivers": [{"name": "file", "webhook_configs": [{"url": receiver + "/alerts", "send_resolved": True}]}],
        })
        dump(folder / "prometheus.yml", {
            "global": {"scrape_interval": "1s", "evaluation_interval": "1s"},
            "rule_files": [str((folder / "rules.yml").resolve())],
            "alerting": {"alertmanagers": [{"static_configs": [{"targets": [f"127.0.0.1:{am}"]}]}]},
            "scrape_configs": [{"job_name": job, "static_configs": [{"targets": [address]}]}
                               for job, address in (("detector", detector.split("//")[1]),
                                                    ("gateway", gateway.split("//")[1]),
                                                    ("exporter", f"127.0.0.1:{export_port}"))],
        })
        prom_url = f"http://127.0.0.1:{pg}"
        await process(stack, folder / "alertmanager.log", alertmanager, "--cluster.listen-address=",
                      f"--web.listen-address=127.0.0.1:{am}", f"--config.file={folder / 'alertmanager.yml'}",
                      f"--storage.path={folder / 'alertmanager'}")
        await process(stack, folder / "prometheus.log", prometheus,
                      f"--web.listen-address=127.0.0.1:{pg}", f"--config.file={folder / 'prometheus.yml'}",
                      f"--storage.tsdb.path={folder / 'prometheus'}")
        await until(lambda: get(client, prom_url + "/-/ready"))
        await until(lambda: get(client, f"http://127.0.0.1:{am}/-/ready"))
        await asyncio.sleep(2)
        injected = time()

        async def request(i, group="drill"):
            start = time()
            async with client.post(gateway + "/v1/completions", headers={"X-Group": group},
                                   json={"prompt": "fixture", "max_tokens": 1, "stress_id": i}) as response:
                await response.read()
                return response.status, time() - start

        replacement = None
        if name == "exporter-down":
            exporter.terminate()
            await exporter.wait()
        elif name == "tenant-flood":
            flood = [asyncio.create_task(request(i, "flood")) for i in range(32)]
            async def flooded():
                raw = await get(client, gateway + "/metrics")
                if raw:
                    return any(float(line.rsplit(" ", 1)[1]) >= 8 for line in raw.decode().splitlines()
                               if line.startswith('gateway_inflight{group="flood"}'))
                return False
            try:
                await until(flooded, timeout=2)
                seen = 1
            finally:
                await asyncio.gather(*flood, return_exceptions=True)
        else:
            healthy.terminate()
            await healthy.wait()
            flags = {"latency": ("--latency", "2"), "errors": ("--error-rate", "0.3"), "hang": ("--hang",)}
            if name in flags:
                replacement = await backend(*flags[name])
            results = await asyncio.gather(*(request(i) for i in range(20 if name == "errors" else 1)))
            if name == "latency":
                seen = int(results[0][0] == 200 and results[0][1] >= 1.5)
            else:
                seen = int(any(status >= 400 for status, _ in results))
            if not seen:
                raise RuntimeError(f"{name}: fault probe did not observe the injected condition")

        async def firing():
            raw = await get(client, prom_url + "/api/v1/alerts")
            if raw:
                for alert in json.loads(raw)["data"]["alerts"]:
                    if alert["labels"]["alertname"] == alert_name and alert["state"] == "firing":
                        return datetime.fromisoformat(alert["activeAt"].replace("Z", "+00:00")).timestamp()
            return None

        async def notification(tag):
            if notifications.is_file():
                for line in notifications.read_text(encoding="utf-8").splitlines():
                    row = json.loads(line)
                    if row["subject"].startswith(tag):
                        return row
            return None

        fired = await until(firing)
        opened = await until(lambda: notification("[INCIDENT OPEN]"))
        if name == "exporter-down":
            await process(stack, folder / "exporter-recovered.log", *mock_cmd, "--port", export_port)
        elif name != "tenant-flood":
            if replacement:
                replacement.terminate()
                await replacement.wait()
            await backend()
        seen = 0
        closed = await until(lambda: notification("[RESOLVED]"))
        resolved = next(row["ts"] for row in closed["incident"]["timeline"] if row["event"] == "resolved")
        return {"scenario": name, "label": "mock backend, CPU", "fault_injected": injected, "alert_fired": fired,
                "notified": opened["notified_at"], "resolved": resolved,
                "mttd_s": fired - injected, "notify_s": opened["notified_at"] - fired,
                "mttr_s": resolved - injected}


async def run(args):
    results = []
    args.out.mkdir(parents=True, exist_ok=True)
    for name in SCENARIOS[:args.drills]:
        # An explicit latency on the otherwise healthy mock makes the flood observable.
        results.append(await drill(name, args.out / name, args.prometheus, args.alertmanager))
        (args.out / "results.json").write_text(json.dumps({"label": "mock backend, CPU", "drills": results},
                                                        indent=2) + "\n", encoding="utf-8")
        lines = ["# Drills (mock backend, CPU)", "",
                 "MTTD is injection to firing. Notify is firing to FileChannel. MTTR is injection to incident resolution.",
                 "", "| Fault | MTTD (s) | Time to notify (s) | MTTR (s) |", "|---|---:|---:|---:|"]
        lines.extend(f"| {r['scenario']} | {r['mttd_s']:.3f} | {r['notify_s']:.3f} | {r['mttr_s']:.3f} |" for r in results)
        (args.out / "results.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--drills", choices=range(1, 7), type=int, default=6)
    parser.add_argument("--out", default=ROOT / "out/drills", type=Path)
    parser.add_argument("--prometheus", default=shutil.which("prometheus"))
    parser.add_argument("--alertmanager", default=shutil.which("alertmanager"))
    args = parser.parse_args()
    if not args.prometheus or not args.alertmanager:
        parser.error("Prometheus and Alertmanager binaries are required")
    asyncio.run(run(args))
