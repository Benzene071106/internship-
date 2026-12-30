"""Fault scorecard: do the production alerts page for real faults, and stay quiet otherwise?

    python -m stress.scorecard --out out/scorecard

Each lane is a separate stack: two mock vLLM replicas, the real Gateway, Prometheus with every production rule file
unchanged, Alertmanager with the production routing, and the real notifier. Faults and harmless events follow each other
with time to recover in between. Everything runs in real time, because shortened windows would test different rules.
The plan, the scoring and the pass marks are in docs/scorecard.md and were fixed before the first run.
"""
import argparse
import asyncio
from contextlib import AsyncExitStack
from dataclasses import dataclass, field, replace
import json
from pathlib import Path
import random
import shutil
from time import time

import aiohttp
from aiohttp import web
from prometheus_client import CollectorRegistry, Counter, Gauge, generate_latest
import yaml

from gateway.app import create_app, load_config
from incidents.notify import FileChannel, IncidentBook, Notifier, create_app as notifier_app
from monitoring.probe import Probe
from monitoring.render_rules import render
from scripts.drills import get, port, process, until

ROOT = Path(__file__).resolve().parents[1]
TENANTS = ("ChatGPT-API log", "GPT-4-API log")
WARM_UP_S, EVENT_S, RECOVERY_S, GRACE_S = 300, 300, 360, 180
BARS = {"recall": 0.90, "precision": 0.80, "pages_per_incident": 1.5}


@dataclass(frozen=True)
class Event:
    name: str
    tier: str  # "page": must page. "ticket": must open a ticket and not page. "none": must not page.
    seconds: int = EVENT_S
    recovery: int = RECOVERY_S


LANES = (
    (Event("quiet", "none"), Event("gateway-crash", "page"), Event("clients-give-up", "none"), Event("errors-30-percent", "page")),
    (Event("rolling-restart", "none"), Event("hang", "page"), Event("no-traffic", "none"), Event("kv-cache-climbs", "page", 720)),
    (Event("tenant-over-cap", "none"), Event("all-replicas-down", "page"), Event("process-cleanup-xid", "none"),
     Event("slow-first-token", "page", 600)),
    (Event("one-long-generation", "none"), Event("gpu-critical-xid", "page"), Event("traffic-triples", "none"),
     Event("one-replica-lost", "ticket")),
)
# Written together with the changes to the rules after run 1. They cover faults that LANES does not have.
NEW_LANES = (
    (Event("gateway-restart-40-s", "none"), Event("one-replica-hangs", "page"), Event("long-non-streaming-answer", "none"),
     Event("one-tenant-slow", "page", 600)),
    (Event("invalid-requests", "none"), Event("vllm-crash-loop", "page"), Event("slow-night-trickle", "none", 600),
     Event("errors-for-one-tenant", "page")),
    (Event("just-inside-the-target", "none", 600), Event("gateway-crash-loop", "page"), Event("gpu-exporter-dies", "ticket", 480),
     Event("tokens-come-slowly", "ticket", 600)),
    (Event("one-minute-burst", "none"), Event("hang-without-traffic", "page"), Event("one-replica-restarts-for-90-s", "none"),
     Event("uncorrectable-memory-error", "page")),
)
# The data is wrong and the server is fine, or both are wrong. See "Wrong data" in docs/scorecard.md.
TELEMETRY_LANES = (
    (Event("a-metric-is-renamed", "ticket", 480), Event("gpu-exporter-freezes", "ticket"),
     Event("hang-while-a-metric-is-gone", "page", 480)),
    (Event("another-vllm-is-read", "ticket", 780), Event("cache-in-percent", "ticket"), Event("source-drops-out-again-and-again", "ticket", 480)),
)
PLANS = {"original": LANES, "new": NEW_LANES, "telemetry": TELEMETRY_LANES}


class Server:
    """An app on a fixed port that can crash and come back."""

    def __init__(self, build):
        self.build, self.port, self.runner = build, port(), None

    @property
    def address(self):
        return f"127.0.0.1:{self.port}"

    async def start(self):
        self.runner = web.AppRunner(self.build(), access_log=None, handler_cancellation=True, shutdown_timeout=0.1)
        await self.runner.setup()
        await web.TCPSite(self.runner, "127.0.0.1", self.port, reuse_address=True).start()

    async def stop(self):
        if self.runner:
            runner, self.runner = self.runner, None
            await runner.cleanup()


class Replica:
    def __init__(self, seed):
        self.random = random.Random(seed)
        self.mode, self.kv, self.running, self.tokens = "ok", 0.3, 0, 0
        self.only = None  # The one tenant that the mode applies to.
        self.report = lambda values: values  # What /metrics makes of the truth.

    def app(self):
        async def complete(request):
            body = await request.json()
            self.running += 1

            def mode():
                return self.mode if self.only in (None, body.get("scorecard_tenant")) else "ok"
            try:
                if mode() == "error" and self.random.random() < 0.3:
                    return web.json_response({"error": {"message": "injected"}}, status=500)
                while mode() == "hang":
                    await asyncio.sleep(0.2)
                await asyncio.sleep({"slow": 8, "near": 2.5}.get(mode()) or self.random.uniform(0.05, 0.25))
                response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
                await response.prepare(request)
                for _ in range((body.get("scorecard_seconds") or 3 * (mode() == "trickle")) + 1):
                    await response.write(b'data: {"choices":[{"index":0,"text":"x"}]}\n\n')
                    self.tokens += 1
                    if body.get("scorecard_seconds") or mode() == "trickle":
                        await asyncio.sleep(1)
                await response.write(b'data: {"choices":[],"usage":{"prompt_tokens":8,"completion_tokens":4}}\n\ndata: [DONE]\n\n')
                return response
            finally:
                self.running -= 1

        async def health(_):
            return web.Response(text="ok")

        async def metrics(_):
            values = {"num_requests_running": self.running, "num_requests_waiting": 0, "kv_cache_usage_perc": self.kv,
                      "generation_tokens_total": self.tokens}
            return web.Response(text="".join(f"vllm:{name} {value}\n" for name, value in self.report(values).items()))
        app = web.Application()
        app.router.add_post("/v1/completions", complete)
        app.router.add_get("/health", health)
        app.router.add_get("/metrics", metrics)
        return app


class Gpu:
    """The exporter's series, driven by hand. The exporter itself has its own tests."""

    def __init__(self):
        self.registry = CollectorRegistry()
        self.xids = Counter("nvml_xid_errors", "x", ["kind"], registry=self.registry)
        self.ecc = Counter("nvml_ecc_errors", "x", ["type"], registry=self.registry)
        for kind in ("critical", "informational", "other"):
            self.xids.labels(kind)
        for kind in ("corrected", "uncorrected"):
            self.ecc.labels(kind)
        Gauge("nvml_gpu_readable", "x", registry=self.registry).set(1)
        self.last_read = None  # None: now
        Gauge("nvml_last_read_timestamp_seconds", "x", registry=self.registry).set_function(lambda: self.last_read or time())

    def app(self):
        async def metrics(_):
            return web.Response(body=generate_latest(self.registry), headers={"Content-Type": "text/plain; version=0.0.4"})
        app = web.Application()
        app.router.add_get("/metrics", metrics)
        return app


@dataclass
class Lane:
    folder: Path
    seed: int
    rate: float = 1.0
    patience: float = 1.0  # Share of clients that wait for their answer.
    tasks: set = field(default_factory=set)
    outcomes: list = field(default_factory=list)

    def spawn(self, work):
        task = asyncio.create_task(work)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    async def start(self, stack, prometheus, alertmanager):
        self.folder.mkdir(parents=True)
        self.random = random.Random(self.seed)
        self.client = await stack.enter_async_context(aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=0)))
        self.replicas = [Replica(self.seed + n) for n in range(2)]
        self.backends = [Server(replica.app) for replica in self.replicas]
        self.gpu = Gpu()
        self.exporter = exporter = Server(self.gpu.app)
        urls = tuple(f"http://{backend.address}" for backend in self.backends)
        self.notifications = self.folder / "notifications.jsonl"
        self.gateway, notifier = self.make_gateway(urls), self.make_notifier()
        probe = Server(lambda: Probe(f"http://{self.gateway.address}").app())
        for server in (*self.backends, exporter, self.gateway, notifier, probe):
            await server.start()
            stack.push_async_callback(server.stop)
        await self.watch(stack, prometheus, alertmanager, notifier, {
            "gateway": [self.gateway], "vllm": self.backends, "nvml": [exporter], "notifier": [notifier], "probe": [probe]})

    def make_gateway(self, urls):
        config = replace(load_config(ROOT / "configs/gateway.yaml"), upstream_url=urls[0], upstream_urls=urls, timeout_s=600,
                         group_limits={"batch": 2}, log_path=self.folder / "gateway.jsonl")
        return Server(lambda: create_app(config))

    def make_notifier(self):
        book = IncidentBook(postmortems=self.folder / "postmortems", state=self.folder / "incidents.sqlite")
        return Server(lambda: notifier_app(Notifier([FileChannel(self.notifications)], book, max_per_minute=1000)))

    async def watch(self, stack, prometheus, alertmanager, notifier, jobs):
        """Start Prometheus and Alertmanager with the production rules and routing."""
        rules = self.folder / "rules"
        rules.mkdir()
        for name in ("availability.yml", "predictive.yml"):
            shutil.copy(ROOT / "monitoring/rules" / name, rules / name)
        slos = yaml.safe_load((ROOT / "configs/slos.yaml").read_text(encoding="utf-8"))
        (rules / "slo_burn.yml").write_text(yaml.safe_dump(render(slos, 1)), encoding="utf-8")
        routing = yaml.safe_load((ROOT / "monitoring/alertmanager.yml").read_text(encoding="utf-8"))
        for receiver in routing["receivers"]:
            for hook in receiver.get("webhook_configs", ()):
                hook["url"] = f"http://{notifier.address}/alerts"
        am, self.prom = port(), f"http://127.0.0.1:{(prom_port := port())}"
        (self.folder / "alertmanager.yml").write_text(yaml.safe_dump(routing), encoding="utf-8")
        (self.folder / "prometheus.yml").write_text(yaml.safe_dump({
            "global": {"scrape_interval": "15s", "evaluation_interval": "15s"},
            "rule_files": [str((rules / "*.yml").resolve())],
            "alerting": {"alertmanagers": [{"static_configs": [{"targets": [f"127.0.0.1:{am}"]}]}]},
            "scrape_configs": [{"job_name": job, "static_configs": [{"targets": [server.address for server in servers]}]}
                               for job, servers in jobs.items()]
            + [{"job_name": "prometheus", "static_configs": [{"targets": [f"127.0.0.1:{prom_port}"]}]},
               {"job_name": "alertmanager", "static_configs": [{"targets": [f"127.0.0.1:{am}"]}]}]}), encoding="utf-8")
        await process(stack, self.folder / "alertmanager.log", alertmanager, "--cluster.listen-address=",
                      f"--web.listen-address=127.0.0.1:{am}", f"--config.file={self.folder / 'alertmanager.yml'}",
                      f"--storage.path={self.folder / 'alertmanager'}")
        await process(stack, self.folder / "prometheus.log", prometheus, f"--web.listen-address=127.0.0.1:{prom_port}",
                      f"--config.file={self.folder / 'prometheus.yml'}", f"--storage.tsdb.path={self.folder / 'prometheus'}")
        await until(lambda: get(self.client, self.prom + "/-/ready"), timeout=90)
        await until(lambda: get(self.client, f"http://127.0.0.1:{am}/-/ready"), timeout=90)

    async def request(self, tenant, seconds=0, wait=30.0, **extra):
        start = time()
        try:
            async with self.client.post(f"http://{self.gateway.address}/v1/completions", headers={"X-Group": tenant},
                                        json={"prompt": "x", "max_tokens": 4, "stream": True, "scorecard_seconds": seconds,
                                              "scorecard_tenant": tenant, **extra},
                                        timeout=aiohttp.ClientTimeout(total=wait)) as reply:
                await reply.read()
                status = reply.status
        except (aiohttp.ClientError, TimeoutError):
            status = None
        self.outcomes.append((start, tenant, status))

    async def traffic(self, tenant):
        """Poisson arrivals, one request per second on average, that do not wait for earlier answers."""
        source = random.Random(f"{self.seed}-{tenant}")
        while True:
            await asyncio.sleep(source.expovariate(max(self.rate, 0.001)) if self.rate else 1)
            if self.rate:
                gives_up = source.random() >= self.patience
                self.spawn(self.request(tenant, 2 if gives_up else 0, 0.5 if gives_up else 30.0))

    async def inject(self, event):
        """Hold the event for its whole length, then undo it."""
        def modes(mode, only=None):
            for replica in self.replicas:
                replica.mode, replica.only = mode, only

        async def flap(servers, up, down):
            while remaining():
                await asyncio.gather(*(server.stop() for server in servers))
                await asyncio.sleep(min(down, remaining()))
                await asyncio.gather(*(server.start() for server in servers))
                await asyncio.sleep(min(up, remaining()))
        name, end = event.name, asyncio.get_running_loop().time() + event.seconds
        remaining = lambda: max(0, end - asyncio.get_running_loop().time())  # noqa: E731
        if name in ("errors-30-percent", "hang", "slow-first-token"):
            modes({"errors-30-percent": "error", "hang": "hang", "slow-first-token": "slow"}[name])
        elif name == "gateway-crash":
            await self.gateway.stop()
        elif name in ("all-replicas-down", "one-replica-lost"):
            for backend in self.backends[name == "one-replica-lost":]:
                await backend.stop()
        elif name == "gpu-critical-xid":
            self.gpu.xids.labels("critical").inc()
        elif name == "clients-give-up":
            self.patience = 0.5
        elif name == "no-traffic":
            self.rate = 0
        elif name == "traffic-triples":
            self.rate = 3.0
        elif name == "one-long-generation":
            self.spawn(self.request("research", seconds=max(1, int(event.seconds * 0.8)), wait=event.seconds))
        elif name == "rolling-restart":
            for backend in self.backends:
                await backend.stop()
                await asyncio.sleep(min(20, remaining()))
                await backend.start()
                await asyncio.sleep(min(20, remaining()))
        elif name == "tenant-over-cap":
            while remaining():
                await asyncio.gather(*(self.request("batch") for _ in range(20)), asyncio.sleep(1))
        elif name == "process-cleanup-xid":
            while remaining():
                self.gpu.xids.labels("informational").inc()
                self.gpu.ecc.labels("corrected").inc()
                await asyncio.sleep(min(30, remaining()))
        elif name == "kv-cache-climbs":
            start = self.replicas[0].kv
            while remaining():
                for replica in self.replicas:
                    replica.kv = round(start + (0.97 - start) * (1 - remaining() / event.seconds), 4)
                await asyncio.sleep(min(5, remaining()))
        elif name == "gateway-restart-40-s":
            await self.gateway.stop()
            await asyncio.sleep(min(40, remaining()))
            await self.gateway.start()
        elif name == "one-minute-burst":
            self.rate = 10.0
            await asyncio.sleep(min(60, remaining()))
            self.rate = 1.0
        elif name == "hang-without-traffic":
            self.rate = 0
            modes("hang")
        elif name == "one-replica-restarts-for-90-s":
            await self.backends[1].stop()
            await asyncio.sleep(min(90, remaining()))
            await self.backends[1].start()
        elif name == "uncorrectable-memory-error":
            self.gpu.ecc.labels("uncorrected").inc()
        elif name == "one-replica-hangs":
            self.replicas[1].mode = "hang"
        elif name == "long-non-streaming-answer":
            self.spawn(self.request("research", seconds=max(1, int(event.seconds * 0.8)), wait=event.seconds, stream=False))
        elif name in ("one-tenant-slow", "errors-for-one-tenant"):
            modes("slow" if name == "one-tenant-slow" else "error", TENANTS[1])
        elif name == "invalid-requests":
            while remaining():
                await asyncio.gather(*(self.request(TENANTS[0], stream="yes") for _ in range(5)), asyncio.sleep(1))
        elif name == "vllm-crash-loop":
            await flap(self.backends, up=20, down=40)
        elif name == "gateway-crash-loop":
            await flap([self.gateway], up=20, down=40)
        elif name == "slow-night-trickle":
            modes("slow")
            self.rate = 1 / 120
        elif name == "just-inside-the-target":
            modes("near")
        elif name == "gpu-exporter-dies":
            await self.exporter.stop()
        elif name == "tokens-come-slowly":
            modes("trickle")
        elif name in ("a-metric-is-renamed", "hang-while-a-metric-is-gone"):
            gone = "kv_cache_usage_perc" if name == "a-metric-is-renamed" else "num_requests_running"
            for replica in self.replicas:
                replica.report = lambda values: {("renamed" if key == gone else key): value for key, value in values.items()}
            if name == "hang-while-a-metric-is-gone":
                modes("hang")
        elif name == "gpu-exporter-freezes":
            self.gpu.last_read = time()
        elif name == "another-vllm-is-read":
            for replica in self.replicas:
                replica.report = lambda values, tokens=replica.tokens: {**values, "num_requests_running": 0, "generation_tokens_total": tokens}
        elif name == "cache-in-percent":
            for replica in self.replicas:
                replica.report = lambda values: {**values, "kv_cache_usage_perc": 100 * values["kv_cache_usage_perc"]}
        elif name == "source-drops-out-again-and-again":
            await flap([self.exporter], up=60, down=45)
        await asyncio.sleep(remaining())
        modes("ok")
        self.rate, self.patience = 1.0, 1.0
        for replica in self.replicas:
            replica.kv, replica.report = 0.3, lambda values: values
        self.gpu.last_read = None
        for server in (self.gateway, self.exporter, *self.backends):
            if server.runner is None:
                await server.start()

    async def run(self, events, prometheus, alertmanager, scale):
        async with AsyncExitStack() as stack:
            await self.start(stack, prometheus, alertmanager)
            for tenant in TENANTS:
                self.spawn(self.traffic(tenant))
            await asyncio.sleep(WARM_UP_S * scale)
            timeline = []
            for event in events:
                event = replace(event, seconds=max(1, round(event.seconds * scale)))
                timeline.append({"name": event.name, "tier": event.tier, "start": time(), "seconds": event.seconds})
                print(f"lane {self.seed}: {event.name}", flush=True)
                await self.inject(event)
                timeline[-1]["end"] = time()
                await asyncio.sleep(event.recovery * scale)
            for task in list(self.tasks):
                task.cancel()
            await asyncio.gather(*self.tasks, return_exceptions=True)
        opened, paged = [], set()
        if self.notifications.is_file():
            for line in self.notifications.read_text(encoding="utf-8").splitlines():
                row = json.loads(line)
                urgent, incident = row["incident"]["severity"] in ("page", "critical"), row["incident"]["id"]
                # An open ticket that becomes a page counts. A reminder that nobody acknowledged a page does not.
                if row["subject"].startswith("[INCIDENT OPEN]") or (row["subject"].startswith("[INCIDENT ESCALATED]")
                                                                    and urgent and incident not in paged):
                    paged.update([incident] if urgent else [])
                    opened.append({"at": row["notified_at"], "alert": row["incident"]["alertname"],
                                   "group": row["incident"]["group"], "severity": row["incident"]["severity"]})
        first = timeline[0]["start"]
        warm = [status for start, _, status in self.outcomes if start < first]
        return {"seed": self.seed, "events": timeline, "opened": opened,
                "warm_up": {"requests": len(warm), "ok": sum(status == 200 for status in warm)}}


def score(lanes, grace=GRACE_S):
    """Match every opened incident to the event it falls in, up to `grace` seconds after that event ended."""
    events, stray = [], []
    for lane in lanes:
        rows = [{**event, "lane": lane["seed"], "opened": []} for event in lane["events"]]
        for incident in lane["opened"]:
            home = next((row for row in rows if row["start"] <= incident["at"] <= row["end"] + grace), None)
            (home["opened"] if home else stray).append(incident)
        events += rows

    def of(row, *severities):
        return [incident for incident in row["opened"] if incident["severity"] in severities]
    for row in events:
        pages, tickets = of(row, "page", "critical"), of(row, "ticket", "warning")
        row["pages"], row["tickets"] = len(pages), len(tickets)
        noticed = pages if row["tier"] == "page" else tickets
        row["detected"] = bool(noticed) if row["tier"] != "none" else None
        row["seconds_to_notify"] = round(min(i["at"] for i in noticed) - row["start"], 1) if noticed and row["tier"] != "none" else None
    faults = [row for row in events if row["tier"] == "page"]
    right = sum(row["pages"] for row in faults)
    false = sum(row["pages"] for row in events if row["tier"] != "page") + sum(i["severity"] in ("page", "critical") for i in stray)
    caught = [row for row in faults if row["detected"]]
    result = {"faults": len(faults), "detected": len(caught), "recall": len(caught) / len(faults) if faults else None,
              "true_pages": right, "false_pages": false, "precision": right / (right + false) if right + false else None,
              "pages_per_incident": right / len(caught) if caught else None,
              "seconds_to_page": sorted(row["seconds_to_notify"] for row in caught)}
    result["passed"] = {"recall": (result["recall"] or 0) >= BARS["recall"], "precision": (result["precision"] or 0) >= BARS["precision"],
                        "pages_per_incident": (result["pages_per_incident"] or 99) <= BARS["pages_per_incident"]}
    result["verdict"] = "PASS" if all(result["passed"].values()) else "FAIL"
    result["valid"] = all(lane["warm_up"]["requests"] and lane["warm_up"]["ok"] / lane["warm_up"]["requests"] >= 0.99 for lane in lanes)
    return result, events, stray


def markdown(result, events, stray):
    def show(value, pattern="{:.2f}"):
        return "none" if value is None else pattern.format(value)
    lines = ["| Lane | Event | Must | Result | Notified after | Pages | Tickets | What opened |", "|---:|---|---|---|---:|---:|---:|---|"]
    for row in events:
        if row["tier"] == "none":
            verdict = "quiet" if not row["pages"] else "**FALSE PAGE**"
        else:
            verdict = "detected" if row["detected"] else "**MISSED**"
            verdict += " (and a false page)" if row["tier"] == "ticket" and row["pages"] else ""
        after = "" if row["seconds_to_notify"] is None else f"{row['seconds_to_notify']:.0f} s"
        names = ", ".join(sorted(f"{i['alert']} ({i['group']})" for i in row["opened"])) or "nothing"
        must = {"page": "page", "ticket": "ticket, no page", "none": "stay quiet"}[row["tier"]]
        lines.append(f"| {row['lane']} | {row['name']} | {must} | {verdict} | {after} | {row['pages']} | {row['tickets']} | {names} |")
    lines += ["", f"Outside every event: {len(stray)} incidents opened.", "", "| Score | Result | Pass mark |", "|---|---:|---:|",
              f"| Recall (faults that paged) | {result['detected']}/{result['faults']} = {show(result['recall'])} | {BARS['recall']:.2f} |",
              f"| Precision (pages that belong to a fault) | {result['true_pages']}/{result['true_pages'] + result['false_pages']} = "
              f"{show(result['precision'])} | {BARS['precision']:.2f} |",
              f"| Pages per detected fault | {show(result['pages_per_incident'])} | {BARS['pages_per_incident']} |", "",
              f"**{result['verdict'] if result['valid'] or result['verdict'] == 'NOT SCORED' else 'INVALID (unhealthy during warm-up)'}**"]
    return "\n".join(lines) + "\n"


async def main(args):
    args.out.mkdir(parents=True)
    plans = [(plan, events) for plan in args.plan for events in PLANS[plan]]
    lanes = await asyncio.gather(*(Lane(args.out / f"lane{seed}", seed).run(events, args.prometheus, args.alertmanager, args.scale)
                                   for seed, (_, events) in enumerate(plans, args.first_seed)))
    for plan in args.plan:  # Each plan has its own score.
        mine = [lane for lane, (name, _) in zip(lanes, plans) if name == plan]
        result, events, stray = score(mine, GRACE_S * args.scale)
        result["scale"] = args.scale
        if args.scale != 1:
            result["valid"], result["verdict"] = False, "NOT SCORED"
        (args.out / f"{plan}.json").write_text(json.dumps({"result": result, "events": events, "outside_events": stray, "lanes": mine},
                                                          indent=1) + "\n", encoding="utf-8")
        (args.out / f"{plan}.md").write_text(markdown(result, events, stray), encoding="utf-8")
        print(f"## {plan}\n\n{markdown(result, events, stray)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--plan", nargs="+", choices=PLANS, default=list(PLANS))
    parser.add_argument("--first-seed", type=int, default=1, help="another number gives the clients other random gaps")
    parser.add_argument("--scale", type=float, default=1.0, help="shorten the timeline to test the harness; such a run scores nothing")
    parser.add_argument("--prometheus", default=shutil.which("prometheus"))
    parser.add_argument("--alertmanager", default=shutil.which("alertmanager"))
    options = parser.parse_args()
    if not options.prometheus or not options.alertmanager:
        parser.error("Prometheus and Alertmanager binaries are required")
    asyncio.run(main(options))
