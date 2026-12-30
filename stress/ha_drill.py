"""Kill each part of a two-Gateway deployment while requests run, and measure what clients notice.

    python -m stress.ha_drill [--out FILE]

Real: two Gateway processes, one PostgreSQL server, its backup and restore scripts, the signals. Not real: vLLM (two mock
servers), the network and the machines (all on this one), and Kubernetes. The client does what a Kubernetes Service and a
careful client do together: it asks only Gateways whose /health passed in the last second, and tries again if the
connection was refused. It never repeats a request that may have started.
"""
import argparse
import asyncio
from collections import Counter
from contextlib import suppress
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
from time import monotonic
from uuid import uuid4

import aiohttp
from aiohttp import web

from stress.postgres import Postgres

ROOT = Path(__file__).resolve().parents[1]
CAP = 8            # The limit of requests at a time for the tenant "capped".
TOKENS = 12        # Of one answer.
ANSWER_SECONDS = 1.2
CONFIG = """
auth: "off"
upstream_urls: {upstreams}
port: {port}
timeout_s: 60
drain_s: 30
log_path: {folder}/requests-{number}.jsonl
slos_path: {root}/configs/slos.yaml
policy_path: {folder}/policy.json
group_limits: {{capped: {cap}}}
shared_limits: {{gateways: 2}}
buckets:
  ttft: [0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 1.5, 2.0, 3.0, 5.0, 10.0, 30.0]
  itl: [0.001, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0]
  e2e: [0.05, 0.1, 0.25, 0.5, 1.0, 1.5, 3.0, 5.0, 10.0, 30.0, 60.0, 120.0]
"""


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Servers:
    """Two mock vLLM servers that know how many requests of each tenant run at once.

    With `base` both pass every request on to that real vLLM, whose model is `model`, and still count."""

    def __init__(self, base=None, model=None):
        self.base, self.model, self.session = base, model, None
        self.running, self.peak, self.ports, self.runners = Counter(), Counter(), [], []

    async def answer(self, request):
        body = await request.json()
        tenant = body["model"]
        self.running[tenant] += 1
        self.peak[tenant] = max(self.peak[tenant], self.running[tenant])
        try:
            if self.base:
                async with self.session.post(self.base + "/v1/completions", json={**body, "model": self.model}) as real:
                    response = web.StreamResponse(status=real.status, headers={"Content-Type": real.headers["Content-Type"]})
                    await response.prepare(request)
                    with suppress(ConnectionResetError):  # Its Gateway was killed. Leaving here ends the request at vLLM too.
                        async for piece in real.content.iter_any():
                            await response.write(piece)
                    return response
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            for number in range(TOKENS):
                await response.write(b'data: {"choices": [{"index": 0, "text": "x"}]}\n\n')
                await asyncio.sleep(ANSWER_SECONDS / TOKENS)
            usage = {"prompt_tokens": 1, "completion_tokens": TOKENS}
            await response.write(b"data: " + json.dumps({"choices": [], "usage": usage}).encode() + b"\n\ndata: [DONE]\n\n")
            return response
        finally:
            self.running[tenant] -= 1

    async def start(self):
        if self.base:  # A new connection each time: vLLM closes idle ones, and that is not what is tested.
            self.session = aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=0, force_close=True),
                                                 timeout=aiohttp.ClientTimeout(total=None))
        for _ in range(2):
            app = web.Application()
            app.router.add_post("/v1/completions", self.answer)
            app.router.add_get("/health", lambda _: web.Response())
            runner = web.AppRunner(app, handler_cancellation=True, access_log=None, shutdown_timeout=1)
            await runner.setup()
            self.ports.append(free_port())
            await web.TCPSite(runner, "127.0.0.1", self.ports[-1]).start()
            self.runners.append(runner)

    async def stop(self):
        for runner in self.runners:
            await runner.cleanup()
        if self.session:
            await self.session.close()


class Fleet:
    def __init__(self, folder, url, upstreams):
        self.folder, self.url = folder, url
        self.ports, self.processes, self.ready = [free_port(), free_port()], [None, None], [False, False]
        (folder / "policy.json").write_text(json.dumps({"daily_token_budget": {"steady": 10 ** 9}}))
        for number, port in enumerate(self.ports):
            (folder / f"gateway-{number}.yaml").write_text(CONFIG.format(
                upstreams=json.dumps([f"http://127.0.0.1:{p}" for p in upstreams]), port=port, folder=folder, number=number,
                root=ROOT, cap=CAP))

    async def start(self, number):
        with (self.folder / f"gateway-{number}.log").open("ab") as log:
            self.processes[number] = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "gateway", "--config", str(self.folder / f"gateway-{number}.yaml"), cwd=ROOT,
                env={**os.environ, "OPS_DATABASE_URL": self.url}, stdout=log, stderr=log)

    async def watch(self, session):
        """The readiness probe."""
        while True:
            for number, port in enumerate(self.ports):
                try:
                    async with session.get(f"http://127.0.0.1:{port}/health", timeout=aiohttp.ClientTimeout(total=1)) as reply:
                        self.ready[number] = reply.status == 200
                except (aiohttp.ClientError, TimeoutError):
                    self.ready[number] = False
            await asyncio.sleep(1)

    async def shared(self, session):
        """How many Gateways count their limits together."""
        up = 0
        for port in self.ports:
            with suppress(aiohttp.ClientError, TimeoutError):
                async with session.get(f"http://127.0.0.1:{port}/metrics") as reply:
                    up += "gateway_shared_limits_up 1.0" in await reply.text()
        return up


class Clients:
    def __init__(self, fleet, session, prompt_words=1, tokens=TOKENS):
        self.fleet, self.session, self.results, self.turn = fleet, session, Counter(), 0
        self.prompt_words, self.tokens, self.slowest = prompt_words, tokens, 0.0

    async def ask(self, tenant):
        body = {"model": tenant, "prompt": f"{uuid4().hex} " + "word " * self.prompt_words, "max_tokens": self.tokens, "stream": True,
                "ignore_eos": True}
        for attempt in range(5):
            ready = [port for port, up in zip(self.fleet.ports, self.fleet.ready) if up] or self.fleet.ports
            self.turn += 1
            url = f"http://127.0.0.1:{ready[self.turn % len(ready)]}/v1/completions"
            began = monotonic()
            try:
                async with self.session.post(url, headers={"X-Group": tenant}, json=body) as reply:
                    answer = await reply.read()
                    if reply.status == 429:
                        return "refused_by_limit"
                    if reply.status != 200:
                        return f"http_{reply.status}"
                    if b"[DONE]" not in answer:
                        return "cut_off"
                    self.slowest = max(self.slowest, monotonic() - began)
                    return "ok"
            except aiohttp.ClientConnectorError:
                self.results["connection_refused_then_retried"] += 1
                await asyncio.sleep(0.3)
            except (aiohttp.ClientError, ConnectionError):
                return "cut_off"
        return "gave_up"

    async def steady(self):
        while True:
            self.results[await self.ask("steady")] += 1

    async def capped(self):
        while True:
            if (result := await self.ask("capped")) != "ok":
                self.results["capped_" + result] += 1
                await asyncio.sleep(0.2)
            else:
                self.results["capped_ok"] += 1


async def until(condition, seconds):
    """Seconds until the condition holds, or None."""
    began = monotonic()
    while monotonic() - began < seconds:
        if await condition():
            return round(monotonic() - began, 1)
        await asyncio.sleep(0.1)
    return None


async def drill(folder, base=None, model=None, steady=20, prompt_words=1, tokens=TOKENS, longer=1):
    """With `base`: the same drill in front of a real vLLM. There is only one of those, so it is not killed."""
    database = Postgres(folder / "postgres")
    backup = folder / "postgres" / "backup"
    backup.mkdir()
    if database.user:
        os.chown(backup, *(getattr(__import__("pwd").getpwnam(database.user), name) for name in ("pw_uid", "pw_gid")))
    os.environ.update(BACKUP_DIR=str(backup), PGHOST="127.0.0.1", PGPORT=str(database.port), PGUSER="ops", PGDATABASE="postgres",
                      PATH=f"{Path(database.program('postgres')).parent}:{os.environ['PATH']}")
    database.create()
    database.start()
    copier = subprocess.Popen([ROOT / "deploy/k8s/base/postgres/backup.sh"], user=database.user, cwd=database.folder)

    async def copied():
        return any(backup.glob("run-*Z/complete"))
    if await until(copied, 30) is None:
        raise SystemExit("There is no backup")

    servers = Servers(base, model)
    await servers.start()
    fleet = Fleet(folder, database.url, servers.ports)
    report, tasks = {}, []
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=0)) as session:
        clients = Clients(fleet, session, prompt_words, tokens)

        async def both_shared():
            return await fleet.shared(session) == 2

        async def both_ready():
            return all(fleet.ready)

        async def step(name, action, seconds):
            """Run the action under load, and report what clients got from its start until some seconds after it."""
            clients.results.clear()
            servers.peak.clear()
            clients.slowest, began = 0.0, monotonic()
            details = await action() or {}
            await asyncio.sleep(seconds * longer)
            report[name] = {**details, "answers_per_second": round(clients.results["ok"] / (monotonic() - began), 1),
                            "slowest_answer_s": round(clients.slowest, 1), "clients": dict(sorted(clients.results.items())),
                            "most_capped_at_once": servers.peak["capped"]}
            print(name, json.dumps(report[name]), flush=True)

        async def nothing():
            pass

        async def rolling():
            codes, began = [], monotonic()
            for number in range(2):
                old = fleet.processes[number]
                old.send_signal(signal.SIGTERM)
                await old.wait()
                await fleet.start(number)
                await until(both_ready, 20)
                await asyncio.sleep(1)
                codes.append(old.returncode)
            return {"exit_codes": codes, "seconds_for_both": round(monotonic() - began, 1)}

        async def kill_gateway():
            fleet.processes[0].kill()
            await fleet.processes[0].wait()

            async def slots_back():
                return servers.running["capped"] >= CAP
            await asyncio.sleep(0.5)
            slots = await until(slots_back, 30)
            await fleet.start(0)
            return {"seconds_until_its_slots_are_free": slots, "seconds_until_ready_again": await until(both_ready, 20)}

        async def kill_server():
            await servers.runners[0].cleanup()

        async def kill_database():
            await asyncio.to_thread(database.kill)

        async def used():
            value = await asyncio.to_thread(database.query, "SELECT coalesce(max(used), 0) FROM gateway_tenants WHERE tenant = 'steady'")
            return int(value)

        async def restore():
            """The disk is gone. Rebuild the database from the copy and the archived log."""
            before = await used()
            await asyncio.to_thread(database.kill)
            began = monotonic()
            database.data.rename(folder / "postgres" / "lost")
            await asyncio.to_thread(database.command, str(ROOT / "deploy/k8s/base/postgres/restore.sh"), str(database.data))
            await asyncio.to_thread(database.start)
            restored = await used()
            back = round(monotonic() - began, 1)
            return {"seconds_until_the_database_answers": back, "tokens_counted_before": before, "tokens_restored": restored,
                    "seconds_until_limits_are_shared_again": await until(both_shared, 30)}

        try:
            for number in range(2):
                await fleet.start(number)
            tasks.append(asyncio.create_task(fleet.watch(session)))
            if await until(both_ready, 30) is None or await until(both_shared, 10) is None:
                raise SystemExit("The Gateways did not start: " + (folder / "gateway-0.log").read_text())
            tasks += [asyncio.create_task(clients.steady()) for _ in range(steady)]
            tasks += [asyncio.create_task(clients.capped()) for _ in range(CAP + 6)]
            await asyncio.sleep(2 * longer)
            await step("nothing_fails", nothing, 4)
            await step("rolling_update", rolling, 2)
            await step("gateway_killed", kill_gateway, 3)
            if not base:
                await step("vllm_server_killed", kill_server, 3)
            await step("database_killed", kill_database, 5)
            await asyncio.to_thread(database.start)
            await until(both_shared, 30)
            await asyncio.sleep(8)  # The copier starts a new run after the crash.
            await step("database_restored_from_backup", restore, 4)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for process in fleet.processes:
                if process and process.returncode is None:
                    process.kill()
                    await process.wait()
            await servers.stop()
            copier.terminate()
            copier.wait()
            with suppress(Exception):
                database.kill()
    return report


def problems(report):
    """What breaks the promises of docs/high_availability.md."""
    found = []
    for name, part in report.items():
        clients = part["clients"]
        allowed = {"ok", "capped_ok", "capped_refused_by_limit", "connection_refused_then_retried"}
        if name in ("gateway_killed", "vllm_server_killed"):  # Answers that ran there are lost.
            allowed |= {"cut_off", "capped_cut_off", "http_502", "capped_http_502"}
        found += [f"{name}: {key} {value}" for key, value in clients.items() if key not in allowed]
        if not clients.get("ok"):
            found.append(f"{name}: no request succeeded")
        # Without the database each Gateway enforces half. One that already ran more than half may finish those first.
        limit = CAP + CAP // 2 if name.startswith("database") else CAP
        if part["most_capped_at_once"] > limit:
            found.append(f"{name}: {part['most_capped_at_once']} requests at once, the limit is {limit}")
    if any(report["rolling_update"]["exit_codes"]):
        found.append("rolling_update: a Gateway did not stop cleanly")
    if (report["gateway_killed"]["seconds_until_its_slots_are_free"] or 99) > 20:
        found.append("gateway_killed: its slots stayed taken")
    restored = report["database_restored_from_backup"]
    if restored["seconds_until_limits_are_shared_again"] is None or restored["tokens_restored"] < restored["tokens_counted_before"]:
        found.append("database_restored_from_backup: failed")
    return found


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="ha-drill-") as folder:
        os.chmod(folder, 0o755)
        (Path(folder) / "postgres").mkdir()
        report = asyncio.run(drill(Path(folder)))
    found = problems(report)
    if args.out:
        args.out.write_text(json.dumps({"passed": not found, "problems": found, "drills": report}, indent=2) + "\n")
    print("\n".join(found) or "PASS")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
