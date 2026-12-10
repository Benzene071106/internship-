"""Run a laptop-only monitoring stress test with pinned local binaries."""
import argparse
import asyncio
from collections import Counter
from contextlib import ExitStack
import json
from pathlib import Path
import socket
import subprocess
import time

import aiohttp
from aiohttp import web
import yaml

from monitoring import heartbeat_checker
from monitoring.incidents import Store, create_app
from monitoring.render_alertmanager import render as render_alertmanager
from monitoring.render_rules import render as render_rules


ROOT = Path(__file__).resolve().parents[1]
TIERS = ("page", "ticket", "info")
FRACTIONS = (1.0, 0.50, 0.20, 0.0)
COMPRESSION = 10000
DUPLICATE_REQUESTS = 32


def report(message):
    print(message, flush=True)


def ports():
    with ExitStack() as stack:
        sockets = [stack.enter_context(socket.socket()) for _ in range(2)]
        for sock in sockets:
            sock.bind(("127.0.0.1", 0))
        return [sock.getsockname()[1] for sock in sockets]


def write_yaml(path, data):
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def read_yaml(name):
    return yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))


class SyntheticMetrics:
    def __init__(self, targets):
        self.targets = targets
        self.fractions = dict.fromkeys(targets, 0.0)
        self.good = Counter()
        self.scrapes = 0

    async def render(self, request):
        self.scrapes += 1
        count = self.scrapes * 100
        lines = ["# TYPE gateway_ttft_seconds histogram"]
        for group, config in self.targets.items():
            edge = float(config["ttft_p95_s"])
            self.good[group] += round(100 * (1 - self.fractions[group]))
            for probe, good in ((0, self.good[group]), (1, 0)):
                labels = f'group={json.dumps(group)},probe="{probe}"'
                lines.extend([
                    f'gateway_ttft_seconds_bucket{{{labels},le="{edge}"}} {good}',
                    f'gateway_ttft_seconds_bucket{{{labels},le="+Inf"}} {count}',
                    f'gateway_ttft_seconds_count{{{labels}}} {count}',
                ])
        return web.Response(text="\n".join(lines) + "\n",
                            headers={"Content-Type": "text/plain; version=0.0.4"})


class Delivery:
    def __init__(self, path):
        self.path = path
        self.drop_heartbeat = False
        self.heartbeat_failures = 0
        self.first_payload = None
        self.failed_receipt = None

    async def heartbeat(self, request):
        if self.drop_heartbeat:
            self.heartbeat_failures += 1
            return web.Response(status=503)
        payload = await request.json()
        with self.path.open("a", encoding="utf-8") as file:
            file.write(json.dumps({"received_ts": time.time(), "payload": payload}) + "\n")
        return web.Response(status=202)

    @web.middleware
    async def fail_one_ack(self, request, handler):
        # Lose the first acknowledgement after SQLite has committed the receipt.
        response = await handler(request)
        if request.path == "/alerts" and response.status == 202 and self.first_payload is None:
            self.first_payload = await request.json()
            self.failed_receipt = json.loads(response.text)["receipt_id"]
            return web.Response(status=503)
        return response


def episodes(receipts, status):
    return {(a["labels"]["group"], a["labels"]["severity"], a["startsAt"])
            for r in receipts for a in r["payload"]["alerts"]
            if a["status"] == status and a["labels"]["alertname"] == "GatewayTTFTBurn"}


async def eventually(label, test, processes, timeout=45):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        for process in processes:
            if process.poll() is not None:
                raise AssertionError(f"{Path(process.args[0]).name} exited with {process.returncode}")
        try:
            if await test():
                return
        except (aiohttp.ClientConnectionError, TimeoutError):
            pass
        await asyncio.sleep(0.25)
    raise AssertionError(f"timed out waiting for {label}")


def launch(stack, program, flags, log):
    output = stack.enter_context(log.open("wb"))
    process = subprocess.Popen([str(program), *flags], stdout=output, stderr=subprocess.STDOUT)

    def stop():
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)

    stack.callback(stop)
    return process


async def stress(args):
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    slos = read_yaml("configs/slos.yaml")
    metrics = SyntheticMetrics(slos["targets"])
    store = Store(out / "incidents.sqlite3", grace_s=3)
    delivery = Delivery(out / "watchdog.jsonl")
    app = create_app(store)
    app.middlewares.append(delivery.fail_one_ack)
    app.router.add_get("/metrics", metrics.render)
    app.router.add_post("/heartbeat", delivery.heartbeat)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        stub = f"http://127.0.0.1:{runner.addresses[0][1]}"
        prom_port, am_port = ports()
        prom_url, am_url = (f"http://127.0.0.1:{port}" for port in (prom_port, am_port))
        rules = write_yaml(out / "rules.yml", render_rules(slos, COMPRESSION))
        heartbeat_url = out / "heartbeat-url"
        heartbeat_url.write_text(stub + "/heartbeat\n", encoding="utf-8")
        alertmanager = render_alertmanager(read_yaml("monitoring/alertmanager.yml"),
                                           watchdog_url_file=heartbeat_url)
        alertmanager["route"].update(group_wait="1s", group_interval="2s", repeat_interval="4s")
        alertmanager["route"]["routes"][0]["repeat_interval"] = "4s"
        incident = next(r for r in alertmanager["receivers"] if r["name"] == "incidents")
        incident["webhook_configs"][0].update(url=stub + "/alerts", send_resolved=True)
        am_cfg = write_yaml(out / "alertmanager.yml", alertmanager)
        prom_cfg = write_yaml(out / "prometheus.yml", {
            "global": {"scrape_interval": "1s", "scrape_timeout": "800ms", "evaluation_interval": "1s"},
            "rule_files": [str(rules)],
            "scrape_configs": [{"job_name": "synthetic", "static_configs": [{"targets": [stub[7:]]}]}],
            "alerting": {"alertmanagers": [{"static_configs": [{"targets": [am_url[7:]]}]}]},
        })
        with ExitStack() as stack:
            am = launch(stack, args.alertmanager, [
                f"--config.file={am_cfg}", f"--storage.path={out / 'am-data'}",
                f"--web.listen-address={am_url[7:]}", "--cluster.listen-address=",
            ], out / "alertmanager.log")
            prom = launch(stack, args.prometheus, [
                f"--config.file={prom_cfg}", f"--storage.tsdb.path={out / 'prom-data'}",
                f"--web.listen-address={prom_url[7:]}", "--rules.alert.resend-delay=2s",
            ], out / "prometheus.log")
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)) as session:
                await exercise(session, prom_url, am_url, stub, store, delivery, metrics, (prom, am))
    finally:
        await runner.cleanup()


async def exercise(session, prom_url, am_url, stub, store, delivery, metrics, processes):
    async def get(url):
        async with session.get(url) as r:
            r.raise_for_status()
            return await r.json()

    async def firing():
        alerts = (await get(prom_url + "/api/v1/alerts"))["data"]["alerts"]
        return {(a["labels"]["group"], a["labels"]["severity"]) for a in alerts
                if a["labels"]["alertname"] == "GatewayTTFTBurn" and a["state"] == "firing"}

    async def check_heartbeat():
        return heartbeat_checker.check(delivery.path, now=time.time(), timeout_s=9) is None

    async def warm():
        return metrics.scrapes >= 6 and await check_heartbeat()

    try:
        await eventually("six healthy scrapes and Watchdog", warm, processes)
    except AssertionError:
        report(f"Startup diagnostics: {metrics.scrapes} scrapes, {delivery.heartbeat_failures} rejected heartbeats")
        report(json.dumps(await get(prom_url + "/api/v1/alertmanagers")))
        report(json.dumps(await get(am_url + "/api/v2/alerts")))
        raise
    assert not await firing(), "bad probe traffic triggered an alert"
    assert not list(store.export()), "probe traffic or Watchdog reached the incident receiver"
    report("Probe isolation: four groups with 100% bad probes produced no burn webhooks.")

    groups = list(metrics.targets)
    for cycle in range(len(groups)):
        fractions = {group: FRACTIONS[(i + cycle) % len(FRACTIONS)] for i, group in enumerate(groups)}
        metrics.fractions = fractions
        strongest = {(group, TIERS[FRACTIONS.index(ratio)]) for group, ratio in fractions.items() if ratio}
        expected = {(group, tier) for group, ratio in fractions.items()
                    for tier, limit in zip(TIERS, (.72,.30,.05)) if ratio > limit}
        before = episodes(store.export(), "firing")

        async def fired_and_inhibited():
            if await firing() != expected:
                return False
            am_alerts = await get(am_url + "/api/v2/alerts")
            inhibited = {(a["labels"]["group"], a["labels"]["severity"]) for a in am_alerts
                         if a["labels"]["alertname"] == "GatewayTTFTBurn" and a["status"]["inhibitedBy"]}
            seen = {(group, tier) for group, tier, _ in episodes(store.export(), "firing") - before}
            return inhibited == expected - strongest and strongest <= seen

        await eventually(f"cycle {cycle+1} native firing, inhibition and webhook delivery",
                         fired_and_inhibited, processes)
        report(f"Cycle {cycle+1}: {len(expected)} rules firing, {len(strongest)} highest-tier receipts, "
               f"{len(expected-strongest)} lower-tier alerts inhibited.")

        if cycle == 0:
            async def retried():
                payloads = [r["payload"] for r in store.export()]
                first_alerts = delivery.first_payload["alerts"]
                def identity(alert):
                    return alert["labels"], alert["startsAt"], alert["status"]
                wanted = [identity(alert) for alert in first_alerts]
                return sum([identity(alert) for alert in p["alerts"]] == wanted for p in payloads) >= 2

            await eventually("native Alertmanager retry after HTTP 503", retried, processes)

            async def resend():
                async with session.post(stub + "/alerts", json=delivery.first_payload) as response:
                    assert response.status == 202
                    return (await response.json())["receipt_id"]

            ids = await asyncio.gather(*(resend() for _ in range(DUPLICATE_REQUESTS)))
            assert len(set(ids)) == DUPLICATE_REQUESTS
            report(f"Retry verified after lost acknowledgement; {DUPLICATE_REQUESTS} concurrent duplicates persisted.")
            delivery.drop_heartbeat = True

            async def lost():
                return delivery.heartbeat_failures >= 2 and not await check_heartbeat()

            await eventually("Watchdog timeout after heartbeat endpoint returns 503", lost, processes)
            report(f"Watchdog loss detected after {delivery.heartbeat_failures} rejected deliveries.")
            delivery.drop_heartbeat = False
            await eventually("Watchdog recovers after endpoint resumes accepting delivery",
                             check_heartbeat, processes)
            report("Watchdog recovered on a new firing heartbeat.")

        metrics.fractions = dict.fromkeys(groups, 0.0)

        async def recovered():
            after = episodes(store.export(), "firing") - before
            ended = episodes(store.export(), "resolved")
            return not await firing() and after <= ended

        await eventually(f"cycle {cycle+1} native resolution of delivered episodes", recovered, processes)
        report(f"Cycle {cycle+1}: all delivered firing episodes received a matching resolution.")

    # Reopen the database as an operator would and check evidence deduplication.
    persisted = Store(store.path, grace_s=3)

    async def incidents_closed():
        incidents = persisted.list_incidents(time.time())
        return bool(incidents) and all(i["state"] == "resolved" for i in incidents)

    await eventually("incident quiet period and closure", incidents_closed, processes)
    records = list(persisted.export())
    counts = Counter(e["event"] for row in persisted.list_incidents(time.time())
                     for e in persisted.draft(row["id"], time.time())["timeline"])
    sent = episodes(records, "firing")
    ended = episodes(records, "resolved")
    assert {(group, tier) for group, tier, _ in sent} == {(g, t) for g in groups for t in TIERS}
    assert sent <= ended
    assert counts["alert_firing"] == counts["alert_resolved"] == len(sent), counts
    assert all(a["status"] == "firing" and a["labels"]["alertname"] == "Watchdog"
               for line in delivery.path.read_text(encoding="utf-8").splitlines()
               for a in json.loads(line)["payload"]["alerts"])
    report(f"PASS: {len(records)} webhook receipts, {len(sent)} unique firing/resolved episodes, "
           f"{counts['opened']} incidents closed, {metrics.scrapes} scrapes.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prometheus", type=Path, required=True)
    parser.add_argument("--alertmanager", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    asyncio.run(stress(parser.parse_args()))


if __name__ == "__main__":
    main()
