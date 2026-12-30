"""Soak with a fake model: five hours of planted faults, with everything that notices and records them. Plan and pass marks:
docs/evidence/incident_soak_prereg.md. It is not the 24-hour run, and it says nothing about a GPU.

    python -m stress.incident_soak --out out/soak                               # about 5 hours
    python -m stress.incident_soak --out out/soak --cycles 2 --scale 0.02       # tries the harness, scores nothing

Three stacks of the fault scorecard run side by side, each through the same eight events again and again. Here the Gateway and the
notifier are processes of their own, so that their memory can be read, and the notifier also keeps tickets in a stand-in for Jira.
"""
import argparse
import asyncio
from collections import Counter
import json
import os
from pathlib import Path
import shutil
from statistics import median
import sys
from time import time

import yaml

from scripts.drills import get, until
from stress.fake_jira import FakeJira
from stress.gateway_stress import resources
from stress.scorecard import GRACE_S, ROOT, Event, Lane, Server, markdown, score

CYCLES, SAMPLE_S = 3, 15
STACKS = (
    # The Gateway of the first stack is never stopped, so that its memory can be judged.
    (Event("quiet", "none"), Event("hang", "page"), Event("traffic-triples", "none"), Event("errors-30-percent", "page"),
     Event("clients-give-up", "none"), Event("all-replicas-down", "page"), Event("one-minute-burst", "none"), Event("slow-first-token", "page", 600)),
    (Event("gateway-crash", "page"), Event("invalid-requests", "none"), Event("gateway-crash-loop", "page"), Event("rolling-restart", "none"),
     Event("vllm-crash-loop", "page"), Event("tenant-over-cap", "none"), Event("gpu-critical-xid", "page"), Event("no-traffic", "none")),
    (Event("uncorrectable-memory-error", "page"), Event("process-cleanup-xid", "none"), Event("one-replica-hangs", "page"),
     Event("one-replica-restarts-for-90-s", "none"), Event("kv-cache-climbs", "page", 720), Event("gpu-exporter-freezes", "ticket"),
     Event("hang-without-traffic", "page"), Event("cache-in-percent", "ticket")),
)
END = Event("quiet", "none", 600, 300)  # Whatever is still wrong has time to resolve.

# Pass marks, fixed before the run.
PAGES_PER_FAULT = 1.5
GROWTH_MIB = 2.0  # per hour, from the second time through the events to the last


class Child(Server):
    """A program of ours in a process of its own. Stopping it is a crash."""

    def __init__(self, folder, name, command, env=None):
        super().__init__(None)
        self.log, self.command, self.env = folder / f"{name}.log", command, {**os.environ, **(env or {})}

    async def start(self):
        with self.log.open("ab") as log:
            self.runner = await asyncio.create_subprocess_exec(sys.executable, "-m", *map(str, self.command(self.port)), cwd=ROOT, env=self.env, stdout=log, stderr=log)
        import aiohttp
        async with aiohttp.ClientSession() as session:
            await until(lambda: get(session, f"http://{self.address}/metrics"), timeout=60)

    async def stop(self):
        if self.runner:
            runner, self.runner = self.runner, None
            if runner.returncode is None:
                runner.kill()
            await runner.wait()


class Stack(Lane):
    async def start(self, stack, prometheus, alertmanager):
        self.jira = FakeJira()
        self.site = Server(self.jira.app)
        await self.site.start()
        stack.push_async_callback(self.site.stop)
        await super().start(stack, prometheus, alertmanager)
        self.samples = []
        self.spawn(self.sample())

    def make_gateway(self, urls):
        settings = yaml.safe_load((ROOT / "configs/gateway.yaml").read_text(encoding="utf-8"))
        del settings["upstream_url"]
        path = self.folder / "gateway.yaml"
        program = Child(self.folder, "gateway", lambda _: ("gateway", "--config", path))
        settings.update(upstream_urls=list(urls), port=program.port, timeout_s=600, group_limits={"batch": 2}, log_path=str(self.folder / "gateway.jsonl"),
                        slos_path=str(ROOT / "configs/slos.yaml"))
        path.write_text(yaml.safe_dump(settings), encoding="utf-8")
        return program

    def make_notifier(self):
        path = self.folder / "notify.yaml"
        path.write_text(yaml.safe_dump({
            "state": str(self.folder / "incidents.sqlite"), "postmortems": str(self.folder / "postmortems"), "max_per_minute": 1000, "channels": [
                {"type": "file", "path": str(self.notifications)},
                {"type": "jira", "site": f"http://{self.site.address}", "project": "OPS", "user_env": "OPS_JIRA_USER", "token_env": "OPS_JIRA_TOKEN",
                 "done_transition": "Done"}]}), encoding="utf-8")
        self.notifier = Child(self.folder, "notifier", lambda port: ("incidents.notify", "--config", path, "--port", port),
                              {"OPS_JIRA_USER": "ops@example.com", "OPS_JIRA_TOKEN": "t"})
        return self.notifier

    async def sample(self):
        alerts = (self.folder / "firing.jsonl").open("a", encoding="utf-8")  # What Prometheus fires, to tell a lost message from a lasting alert.
        while True:
            try:
                async with self.client.get(self.prom + "/api/v1/alerts") as reply:
                    found = [(row["labels"]["alertname"], row["labels"].get("group", "-"), row["state"]) for row in (await reply.json())["data"]["alerts"]]
                alerts.write(json.dumps({"t": time(), "alerts": found}) + "\n")
                alerts.flush()
            except Exception as error:  # A test fault may stop Prometheus' answer; the next sample tries again.
                alerts.write(json.dumps({"t": time(), "error": type(error).__name__}) + "\n")
            for name, child in (("gateway", self.gateway), ("notifier", self.notifier)):
                if child.runner and child.runner.returncode is None and (found := resources(child.runner.pid)):
                    self.samples.append({"t": time(), "what": name, "pid": child.runner.pid, **found})
            await asyncio.sleep(SAMPLE_S)


def growth(samples, events, cycles):
    """MiB per hour from the median of the second time through the events to that of the last time. The events are the same, so is the load."""
    size = (len(events) - 1) // cycles
    if cycles < 3 or len({row["pid"] for row in samples}) != 1:
        return None  # Too short, or it was restarted.
    parts = [[row for row in samples if events[size * n]["start"] <= row["t"] < events[size * (n + 1)]["start"]] for n in (1, cycles - 1)]
    middle = [(median(row["t"] for row in part), median(row["rss_mib"] for row in part)) for part in parts]
    return (middle[1][1] - middle[0][1]) / ((middle[1][0] - middle[0][0]) / 3600)


def tickets(notifications, issues):
    """Compare what was notified with the stand-in for Jira. Return the incidents and what is wrong."""
    last = {}
    for row in notifications:
        last[row["incident"]["id"]] = row["incident"]
    labels = Counter(label for issue in issues.values() for label in issue["labels"] if label != "ops-incident")
    done = {label for issue in issues.values() for label in issue["labels"] if issue["status"] == "Done"}
    return last, {"pages still open at the end": sum(i["status"] == "open" and i["severity"] in ("page", "critical") for i in last.values()),
                  "incidents without exactly one Jira ticket": sum(labels[f"ops-{name}"] != 1 for name in last) + len(labels.keys() - {f"ops-{name}" for name in last}),
                  "Jira tickets that do not match the end of their incident": sum((f"ops-{name}" in done) != (i["status"] == "resolved") for name, i in last.items())}


def judge(result, events, wrong, grown):
    late = [row for row in events if row["tier"] == "ticket" and not row["detected"]]
    checks = [("faults that did not page", result["faults"] - result["detected"], 0), ("faults that opened no ticket", len(late), 0),
              ("false pages", result["false_pages"], 0), ("pages per detected fault", result["pages_per_incident"], PAGES_PER_FAULT),
              *((name, count, 0) for name, count in wrong.items()),
              *((f"memory of the {name}, MiB per hour", value, GROWTH_MIB) for name, value in grown.items())]
    return [{"check": name, "value": value, "limit": limit, "passed": value is not None and value <= limit} for name, value, limit in checks]


async def main(args):
    args.out = args.out.resolve()
    args.out.mkdir(parents=True)
    began, stacks = time(), [Stack(args.out / f"stack{seed}", seed) for seed in range(1, len(STACKS) + 1)]
    lanes = await asyncio.gather(*(stack.run(events * args.cycles + (END,), args.prometheus, args.alertmanager, args.scale) for stack, events in zip(stacks, STACKS)))
    result, events, stray = score(lanes, GRACE_S * args.scale)
    wrong, grown, incidents = Counter(), {}, 0
    for number, (stack, lane) in enumerate(zip(stacks, lanes), 1):
        rows = [json.loads(line) for line in stack.notifications.read_text(encoding="utf-8").splitlines()] if stack.notifications.is_file() else []
        found, problems = tickets(rows, stack.jira.issues)
        incidents += len(found)
        for name, count in problems.items():
            wrong[name] += count
        for what in ("notifier", "gateway") if number == 1 else ("notifier",):
            value = growth([row for row in stack.samples if row["what"] == what], lane["events"], args.cycles)
            grown[f"{what} {number}"] = None if value is None else round(value, 2)
        (stack.folder / "samples.jsonl").write_text("".join(json.dumps(row) + "\n" for row in stack.samples), encoding="utf-8")
    checks = judge(result, events, wrong, grown)
    requests = Counter(str(status) for stack in stacks for *_, status in stack.outcomes)
    scored = args.scale == 1 and args.cycles == CYCLES
    verdict = "NOT SCORED" if not scored else "INVALID" if not result["valid"] else "PASS" if all(row["passed"] for row in checks) else "FAIL"
    memory = {f"{what} {number}": [round(row["rss_mib"], 1) for row in rows[::max(1, len(rows) // 40)]] for number, stack in enumerate(stacks, 1)
              for what in ("gateway", "notifier") if (rows := [row for row in stack.samples if row["what"] == what])}
    report = {"verdict": verdict, "simulated": True, "hours": round((time() - began) / 3600, 2), "commit": os.environ.get("GITHUB_SHA"), "incidents": incidents,
              "requests": dict(requests), "seconds_to_page": result["seconds_to_page"], "checks": checks, "memory_mib": memory, "outside_events": stray,
              "events": [{key: row[key] for key in ("lane", "name", "tier", "start", "end", "detected", "seconds_to_notify", "pages", "tickets")}
                         | {"opened": sorted(f"{i['alert']} {i['severity']}" for i in row["opened"])} for row in events]}
    (args.out / "report.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    table = "\n".join(f"| {row['check']} | {row['value']} | {row['limit']} | {'yes' if row['passed'] else 'NO'} |" for row in checks)
    (args.out / "report.md").write_text(f"# Soak with a fake model: {verdict}\n\n| Check | Value | Limit | Passed |\n|---|---:|---:|---|\n{table}\n\n"
                                        + markdown({**result, "verdict": "NOT SCORED"}, events, stray), encoding="utf-8")
    print((args.out / "report.md").read_text(encoding="utf-8"))
    return 0 if verdict in ("PASS", "NOT SCORED") else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cycles", type=int, default=CYCLES)
    parser.add_argument("--scale", type=float, default=1.0, help="shorten the timeline to try the harness; such a run scores nothing")
    parser.add_argument("--prometheus", default=shutil.which("prometheus"))
    parser.add_argument("--alertmanager", default=shutil.which("alertmanager"))
    options = parser.parse_args()
    if not options.prometheus or not options.alertmanager:
        parser.error("Prometheus and Alertmanager binaries are required")
    sys.exit(asyncio.run(main(options)))
