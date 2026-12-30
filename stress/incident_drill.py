"""Break everything around the incident notifier while alerts arrive, and count what was lost.

    python -m stress.incident_drill [--out FILE] [--part storm-one|storm-pair|repair]

storm-one   one notifier with SQLite. 120 alerts in 30 s; it is killed three times without warning.
storm-pair  two notifiers with PostgreSQL. The active one is killed twice, and then the database.
repair      a tenant floods a real Gateway. The twin proposes a limit, a second person approves it, the runner applies it and
            restarts the Gateway. Then a repair that breaks the Gateway has to be undone.

Real: the notifier, the runner, the Gateway, the twin, PostgreSQL, the signals. Not real: Slack, the phones, Jira, Alertmanager
and vLLM are stand-ins on this machine. In both storms Slack and Jira are away twice, for 7 to 10 s, and 1 phone message in 10 fails.
"""
import argparse
import asyncio
from collections import Counter, defaultdict
from contextlib import suppress
import json
import os
from pathlib import Path
import random
import re
import signal
import sqlite3
import sys
import tempfile
from time import monotonic, time

import aiohttp
from aiohttp import web
import yaml

from incidents.auth import sha256
from stress.fake_jira import FakeJira
from stress.ha_drill import free_port
from stress.postgres import Postgres

ROOT = Path(__file__).resolve().parents[1]
PEOPLE = ("asha", "ravi")
ALERTS, SECONDS = 120, 30
# The second time comes after the last restart, so that only a later attempt can repair it.
SLACK_AWAY, JIRA_AWAY = ((6, 13), (27, 36)), ((10, 20), (28, 38))
PARTS = ("storm-one", "storm-pair", "repair")


class World:
    """Slack, two phones and Jira."""

    def __init__(self, seed=1):
        self.random, self.began = random.Random(seed), None
        self.slack, self.phones = [], defaultdict(list)
        self.jira = FakeJira(lambda: self.away(JIRA_AWAY))

    def away(self, windows):
        return self.began is not None and any(begin <= monotonic() - self.began < end for begin, end in windows)

    async def start(self):
        async def slack(request):
            text = (await request.json())["text"]
            if self.away(SLACK_AWAY):
                raise web.HTTPServiceUnavailable
            self.slack.append(text)
            return web.Response(text="ok")

        async def phone(request):
            body = await request.json()
            if self.random.random() < 0.1:
                raise web.HTTPServiceUnavailable
            self.phones[body["topic"]].append(body["message"])
            return web.json_response({})
        app = web.Application()
        app.router.add_post("/slack", slack)
        app.router.add_post("/", phone)
        self.runners, self.ports = [], []
        for one in (app, self.jira.app()):
            runner = web.AppRunner(one, access_log=None)
            await runner.setup()
            self.ports.append(free_port())
            await web.TCPSite(runner, "127.0.0.1", self.ports[-1]).start()
            self.runners.append(runner)

    async def stop(self):
        for runner in self.runners:
            await runner.cleanup()

    def environment(self):
        base = f"http://127.0.0.1:{self.ports[0]}"
        return {"OPS_SLACK_URL": base + "/slack", "OPS_JIRA_USER": "ops@example.com", "OPS_JIRA_TOKEN": "t",
                **{f"OPS_PHONE_{name.upper()}": f"{base}/{name}" for name in PEOPLE}}


class Notifiers:
    """Real notifier processes that share one calendar, one key file and one store."""

    def __init__(self, folder, world, copies=1, database=None, **config):
        self.folder, self.ports, self.processes = folder, [free_port() for _ in range(copies)], [None] * copies
        (folder / "oncall.yaml").write_text(yaml.safe_dump({"timezone": "Asia/Kolkata", "people": list(PEOPLE), "start": "2026-01-05T10:00"}))
        self.scopes = {"asha": "operator", "ravi": "operator", "alertmanager": "alerts", "runner": "runner"}
        (folder / "keys").write_text("".join(f"{name} {scope} {sha256(self.key(name).encode()).hexdigest()}\n" for name, scope in self.scopes.items()))
        (folder / "notify.yaml").write_text(yaml.safe_dump({
            "oncall": str(folder / "oncall.yaml"), "keys_file": str(folder / "keys"), "state": str(folder / "incidents.sqlite"),
            "shared_state": database is not None, "postmortems": str(folder / "postmortems"), "max_per_minute": 100_000,
            "retry_seconds": 3, "escalate_after_s": 300, **config, "channels": [
                *({"type": "webhook", "style": "ntfy", "url_env": f"OPS_PHONE_{name.upper()}", "when": "page", "person": name} for name in PEOPLE),
                {"type": "webhook", "style": "slack", "url_env": "OPS_SLACK_URL"},
                {"type": "jira", "site": f"http://127.0.0.1:{world.ports[1]}", "project": "OPS", "user_env": "OPS_JIRA_USER",
                 "token_env": "OPS_JIRA_TOKEN", "done_transition": "Done"}]}))
        self.environment = {**os.environ, **world.environment(), **({"OPS_DATABASE_URL": database} if database else {})}

    @staticmethod
    def key(name):
        return f"key-of-{name}-" + "x" * 24

    async def start(self, number=0):
        with (self.folder / f"notifier-{number}.log").open("ab") as log:
            self.processes[number] = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "incidents.notify", "--config", str(self.folder / "notify.yaml"), "--port", str(self.ports[number]),
                cwd=ROOT, env=self.environment, stdout=log, stderr=log)

    async def kill(self, number=0):
        self.processes[number].kill()
        await self.processes[number].wait()

    async def ask(self, session, who, method, path, number=0, **options):
        """Return (status, body), or (None, "") if nobody answers."""
        try:
            async with session.request(method, f"http://127.0.0.1:{self.ports[number]}{path}", timeout=aiohttp.ClientTimeout(total=5),
                                       headers={"Authorization": f"Bearer {self.key(who)}"}, **options) as reply:
                return reply.status, await reply.text()
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return None, ""

    async def active(self, session):
        for number in range(len(self.ports)):
            if (await self.ask(session, "asha", "GET", "/incidents", number))[0] == 200:
                return number
        return None

    async def until_active(self, session, seconds=40):
        end = monotonic() + seconds
        while (number := await self.active(session)) is None:
            if monotonic() > end:
                raise RuntimeError("no notifier became active")
            await asyncio.sleep(0.1)
        return number

    async def close(self):
        for process in self.processes:
            if process and process.returncode is None:
                process.kill()
                await process.wait()


async def deliver(notifiers, session, name, severity, status, seen):
    """What Alertmanager does: try again until somebody accepts it, and then not again for hours."""
    body = {"alerts": [{"status": status, "fingerprint": name, "labels": {"alertname": name, "group": "t", "severity": severity},
                        "annotations": {"summary": f"about {name}"}}]}
    for attempt in range(600):
        code, _ = await notifiers.ask(session, "alertmanager", "POST", "/alerts", attempt % len(notifiers.ports), json=body)
        if code == 200:
            seen["attempts"] += attempt + 1
            return
        await asyncio.sleep(0.2)
    raise RuntimeError("nobody accepted an alert for two minutes")


async def storm(folder, pair):
    world, database = World(), None
    await world.start()
    if pair:
        (folder / "postgres").mkdir()
        database = Postgres(folder / "postgres")
        await asyncio.to_thread(database.create)
        await asyncio.to_thread(database.start)
    notifiers = Notifiers(folder, world, 2 if pair else 1, database.url if pair else None)
    seen, kills = Counter(), []
    names = {f"Alert{n:03}": "page" if n % 2 else "ticket" for n in range(ALERTS)}
    over = {name for n, name in enumerate(names) if n % 3 == 0}  # These resolve again.

    async def one(session, n, name):
        await asyncio.sleep(n * SECONDS / ALERTS)
        await deliver(notifiers, session, name, names[name], "firing", seen)
        if name in over:
            await asyncio.sleep(4)
            await deliver(notifiers, session, name, names[name], "resolved", seen)

    async def trouble(session):
        for at, what in ((7, "notifier"), (16, "notifier"), (24, "database" if pair else "notifier")):
            await asyncio.sleep(max(0, world.began + at - monotonic()))
            if what == "database":
                await asyncio.to_thread(database.kill)
                await asyncio.sleep(4)
                await asyncio.to_thread(database.start)
                kills.append({"what": what, "away_s": 4})
                continue
            number, began = await notifiers.until_active(session), monotonic()
            await notifiers.kill(number)
            await notifiers.start(number)
            await notifiers.until_active(session)
            kills.append({"what": what, "until_somebody_accepts_alerts_s": round(monotonic() - began, 2)})
    try:
        async with aiohttp.ClientSession() as session:
            await notifiers.start(0)
            await notifiers.until_active(session)
            if pair:
                await notifiers.start(1)
            world.began = monotonic()
            await asyncio.gather(trouble(session), *(one(session, n, name) for n, name in enumerate(names)))
            end = monotonic() + 60
            while monotonic() < end:  # Until every channel has the last word.
                await asyncio.sleep(1)
                text = (await notifiers.ask(session, "asha", "GET", "/metrics", await notifiers.until_active(session)))[1]
                if text and not re.search(r"incident_messages_unsent\{[^}]*\} [1-9]", text) and monotonic() - world.began > SLACK_AWAY[-1][1]:
                    break
            settled = round(monotonic() - world.began - SECONDS, 1)
            await asyncio.sleep(2)
            if pair:
                rows = [json.loads(row) for row in (await asyncio.to_thread(database.query, "SELECT data FROM incidents")).splitlines()]
            else:
                with sqlite3.connect(folder / "incidents.sqlite") as store:
                    rows = [json.loads(data) for data, in store.execute("SELECT data FROM incidents")]
        return judge(world, rows, names, over, kills, settled, seen)
    finally:
        await notifiers.close()
        await world.stop()
        if pair:
            with suppress(Exception):
                await asyncio.to_thread(database.kill)


def judge(world, rows, names, over, kills, settled, seen):
    """Compare what the stand-ins got with what was sent in."""
    stored = Counter(row["alertname"] for row in rows)
    phones = Counter()
    for messages in world.phones.values():
        phones.update(text.split("]")[0].strip("[") + "|" + text.split("] ")[1].split(" ")[0] for text in messages)
    slack = {}
    for text in world.slack:
        slack.setdefault(text.split("] ")[1].split(" ")[0], []).append(text.split("]")[0].strip("["))
    issues = Counter(issue["description"].split("] ")[1].split(" ")[0] for issue in world.jira.issues.values())
    closed = {issue["description"].split("] ")[1].split(" ")[0] for issue in world.jira.issues.values() if issue["status"] == "Done"}
    pages = {name for name, severity in names.items() if severity == "page"}
    rang = Counter({name: phones[f"INCIDENT OPEN|{name}"] for name in pages})
    problems = [f"{what}: {sorted(which)[:5]} and more" if len(which) > 5 else f"{what}: {sorted(which)}" for what, which in {
        "not stored exactly once": {name for name in names if stored[name] != 1},
        "wrong state": {row["alertname"] for row in rows if (row["status"] == "resolved") != (row["alertname"] in over)},
        "a page rang nobody": {name for name in pages if not rang[name] and not phones[f"RESOLVED|{name}"]},
        "not in Slack": set(names) - set(slack),
        "Slack does not know that it is over": {name for name in over if "RESOLVED" not in slack.get(name, ())},
        "no Jira issue": {name for name in names if not issues[name]},
        "Jira issue not closed, or closed too early": closed ^ over}.items() if which]
    return {"alerts": len(names), "accepted_after_attempts": seen["attempts"], "trouble": kills, "all_channels_settled_after_s": settled,
            "pages": len(pages), "pages_that_rang_twice": sum(count > 1 for count in rang.values()),
            "pages_first_heard_when_over": sum(not rang[name] for name in pages),
            "two_jira_issues": sum(count > 1 for count in issues.values()), "problems": problems}


# The repair

GATEWAY = """auth: "off"  # Loopback only.
upstream_url: http://127.0.0.1:{upstream}
port: {port}
timeout_s: 60
log_path: {folder}/requests.jsonl
slos_path: {folder}/slos.yaml
buckets:
  ttft: [0.05, 0.1, 0.5, 1.0, 3.0, 5.0, 10.0, 30.0]
  itl: [0.01, 0.05, 0.1, 0.5, 1.0]
  e2e: [0.1, 0.5, 1.0, 3.0, 5.0, 10.0, 30.0]
"""


class SmallServer:
    """A stand-in for vLLM with few places: whoever comes too late waits for a first token."""

    def __init__(self, places=12, seconds=0.35):
        self.places, self.seconds = asyncio.Semaphore(places), seconds

    async def answer(self, request):
        await request.read()
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        async with self.places:
            await response.prepare(request)
            await response.write(b'data: {"choices": [{"index": 0, "text": "x"}]}\n\n')
            await asyncio.sleep(self.seconds)
        await response.write(b'data: {"choices": [], "usage": {"prompt_tokens": 512, "completion_tokens": 128}}\n\ndata: [DONE]\n\n')
        return response


async def repair(folder):
    world, server = World(), SmallServer()
    await world.start()
    app = web.Application()
    app.router.add_post("/v1/completions", server.answer)
    app.router.add_get("/health", lambda _: web.Response())
    upstream = web.AppRunner(app, access_log=None)
    await upstream.setup()
    vllm, port = free_port(), free_port()
    await web.TCPSite(upstream, "127.0.0.1", vllm).start()
    settings, history = folder / "gateway.yaml", folder / "audit.sqlite"
    settings.write_text("# our gateway\n" + GATEWAY.format(upstream=vllm, port=port, folder=folder))
    (folder / "slos.yaml").write_text(yaml.safe_dump({"window_s": 10, "targets": {"tutor": {"ttft_p95_s": 3.0, "itl_p95_s": 0.1}}}))
    # What systemd does on a real host: end the old process and start a new one.
    (folder / "restart.py").write_text(
        "import os, signal, subprocess, sys, time\nfrom pathlib import Path\nfolder = Path(sys.argv[1])\npid = folder / 'gateway.pid'\n"
        "if pid.exists():\n    try:\n        os.kill(int(pid.read_text()), signal.SIGTERM)\n        time.sleep(1)\n    except ProcessLookupError:\n        pass\n"
        "log = open(folder / 'gateway.log', 'ab')\nchild = subprocess.Popen([sys.executable, '-m', 'gateway', '--config', str(folder / 'gateway.yaml')],\n"
        f"    cwd={str(ROOT)!r}, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)\npid.write_text(str(child.pid))\n")
    restart = [sys.executable, str(folder / "restart.py"), str(folder)]
    twin = [sys.executable, str(folder / "twin.py"), "--audit", str(history)]
    (folder / "twin.py").write_text(f"import sys\nsys.path.insert(0, {str(ROOT)!r})\nfrom twinloop.__main__ import main\n"
                                    "if __name__ == '__main__':\n    raise SystemExit(main())\n")
    check = {"check": ["curl", "-fsS", "-m", "2", f"http://127.0.0.1:{port}/health"], "check_seconds": 8, "timeout_seconds": 30}
    by = ["--gateway", str(settings), "--by", "{approver}"]
    (folder / "remedies.yaml").write_text(yaml.safe_dump({
        "limit-tenant": {"what": "limit one tenant", "changes": True, "params": {"change": "[0-9]+"}, **check, "run": [
            [*twin, "change", "approve", "{change}", "--by", "{approver}", "--reason", "approved on incident {incident}"],
            [*twin, "change", "apply", "{change}", *by], restart],
            "undo": [[*twin, "change", "rollback", "{change}", *by, "--reason", "it did not come back"], restart]},
        "bad-change": {"what": "a change that breaks the Gateway", "changes": True, **check, "run": [
            ["cp", str(settings), str(folder / "good.yaml")], ["cp", str(folder / "slos.yaml"), str(settings)], restart],
            "undo": [["cp", str(folder / "good.yaml"), str(settings)], restart]}}))
    notifiers = Notifiers(folder, world, remedies=str(folder / "remedies.yaml"))
    (folder / "runner-key").write_text(notifiers.key("runner"))
    (folder / "asha-key").write_text(notifiers.key("asha"))
    runner = None

    async def run(*argv):
        process = await asyncio.create_subprocess_exec(*argv, cwd=ROOT, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        text = (await process.communicate())[0].decode()
        if process.returncode:
            raise RuntimeError(f"{argv[1:4]} failed: {text[-800:]}")
        return text

    async def healthy(session, seconds=20):
        end = monotonic() + seconds
        while monotonic() < end:
            with suppress(aiohttp.ClientError, asyncio.TimeoutError):
                async with session.get(f"http://127.0.0.1:{port}/health", timeout=aiohttp.ClientTimeout(total=1)) as reply:
                    if reply.status == 200:
                        return True
            await asyncio.sleep(0.2)
        return False

    async def flood(session, seconds=8):
        """80 requests per second from `batch` and 4 from `tutor`. Return each tenant's waits and answers."""
        waits, codes = defaultdict(list), defaultdict(Counter)

        async def one(group, at):
            await asyncio.sleep(at)
            began = monotonic()
            async with session.post(f"http://127.0.0.1:{port}/v1/completions", headers={"X-Group": group},
                                    json={"model": "m", "prompt": "x", "max_tokens": 128, "stream": True}) as reply:
                await reply.content.readany()
                codes[group][reply.status] += 1
                if reply.status == 200:
                    waits[group].append(monotonic() - began)
                await reply.read()
        await asyncio.gather(*(one(group, n / rate) for group, rate in (("batch", 80), ("tutor", 4)) for n in range(rate * seconds)))
        return {group: {"answers": {str(code): n for code, n in sorted(codes[group].items())},
                        "first_token_p95_s": round(sorted(mine)[int(0.95 * len(mine))], 2)} for group, mine in waits.items()}

    async def settled(session, incident, number, seconds=60):
        end = monotonic() + seconds
        while monotonic() < end:
            found = json.loads((await notifiers.ask(session, "asha", "GET", "/incidents"))[1])["open"]
            entry = next(i for i in found if i["id"] == incident)["remedies"][number - 1]
            if entry["state"] not in ("PROPOSED", "APPROVED", "RUNNING"):
                return entry
            await asyncio.sleep(0.3)
        raise RuntimeError("the remedy did not end")
    report, problems = {}, []

    def expect(what, holds):
        if not holds:
            problems.append(what)
    try:
        await run(*restart)
        await notifiers.start()
        connector = aiohttp.TCPConnector(limit=0)
        async with aiohttp.ClientSession(connector=connector) as session:
            await notifiers.until_active(session)
            expect("the Gateway did not start", await healthy(session))
            runner = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "incidents.runner", "--url", f"http://127.0.0.1:{notifiers.ports[0]}", "--key-file", str(folder / "runner-key"),
                "--catalog", str(folder / "remedies.yaml"), cwd=ROOT, env={**os.environ, "OPS_JIRA_TOKEN": "must-not-leak"})
            before = report["flood_without_limit"] = await flood(session)
            await deliver(notifiers, session, "GatewayTTFTSlow", "page", "firing", Counter())
            incident = json.loads((await notifiers.ask(session, "asha", "GET", "/incidents"))[1])["open"][0]["id"]
            began = time()
            advice = await run(*twin, "advise", str(folder / "requests.jsonl"), "--gateway", str(settings), "--slos", str(folder / "slos.yaml"),
                               "--by", "asha", "--incident", incident, "--url", f"http://127.0.0.1:{notifiers.ports[0]}",
                               "--key-file", str(folder / "asha-key"))
            report["advice"], report["advice_took_s"] = advice.splitlines()[0], round(time() - began, 1)
            if "Proposed as change" not in advice:
                raise RuntimeError(f"the twin proposed nothing: {advice}")
            path = f"/incidents/{incident}/remedies"
            await asyncio.sleep(3)
            expect("something changed before the approval", "group_limits" not in settings.read_text())
            expect("the proposer could approve", (await notifiers.ask(session, "asha", "POST", path + "/1/approve"))[0] == 409)
            expect("the runner could approve", (await notifiers.ask(session, "runner", "POST", path + "/1/approve"))[0] == 403)
            expect("the second person could not approve", (await notifiers.ask(session, "ravi", "POST", path + "/1/approve"))[0] == 200)
            entry, began = await settled(session, incident, 1), time()
            report["limit"] = {"state": entry["state"], "settings": yaml.safe_load(settings.read_text()).get("group_limits")}
            expect(f"the limit was not applied: {entry['output'][-500:]}", entry["state"] == "DONE" and report["limit"]["settings"])
            expect("the comment in gateway.yaml is gone", settings.read_text().startswith("# our gateway"))
            after = report["flood_with_limit"] = await flood(session)
            expect("the limit does not hold", after["batch"]["answers"].get("429", 0) > 0 and set(after["tutor"]["answers"]) == {"200"})
            expect("the other team still waits", after["tutor"]["first_token_p95_s"] < min(3.0, before["tutor"]["first_token_p95_s"]))

            good = settings.read_text()
            await notifiers.ask(session, "asha", "POST", path, json={"name": "bad-change"})
            await notifiers.ask(session, "ravi", "POST", path + "/2/approve")
            entry = await settled(session, incident, 2)
            report["bad_change"] = {"state": entry["state"]}
            expect("a bad change was not undone", entry["state"] == "UNDONE" and settings.read_text() == good and await healthy(session))
            await asyncio.sleep(1)
            asked = [text.split("]")[0].strip("[") for name in PEOPLE for text in world.phones[name]]
            expect("nobody was asked for the approval", "APPROVAL NEEDED" in asked and "REMEDY FINISHED" in asked)
    finally:
        if runner:
            runner.kill()
            await runner.wait()
        with suppress(OSError, ValueError):
            os.kill(int((folder / "gateway.pid").read_text()), signal.SIGKILL)
        await notifiers.close()
        await upstream.cleanup()
        await world.stop()
    return {**report, "problems": problems}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--part", choices=PARTS, action="append")
    args = parser.parse_args(argv)

    async def part(name, folder):
        return name, await (repair(folder) if name == "repair" else storm(folder, name == "storm-pair"))

    async def every(folder):  # Side by side: they share nothing.
        folders = [folder / name for name in args.part or PARTS]
        for one in folders:
            one.mkdir()
        return dict(await asyncio.gather(*(part(one.name, one) for one in folders)))
    with tempfile.TemporaryDirectory(prefix="incident-drill-", ignore_cleanup_errors=True) as folder:
        os.chmod(folder, 0o755)
        report = asyncio.run(every(Path(folder)))
    found = [f"{name}: {problem}" for name, one in report.items() for problem in one["problems"]]
    text = json.dumps({"passed": not found, "problems": found, "drills": report}, indent=2) + "\n"
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    print(text + ("\n".join(found) or "PASS"))
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
