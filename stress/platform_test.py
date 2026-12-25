"""How much does the whole platform carry, does it leak, and are its books right after things broke?

    python -m stress.platform_test load                  about 4 minutes
    python -m stress.platform_test clients               about 2 minutes
    python -m stress.platform_test soak --minutes 1440   a day; the default is 10 minutes

load     requests per second go up step by step until the platform no longer keeps up, with one Gateway and with two.
clients  hundreds, then thousands of clients that all wait for a long answer at the same time.
soak     mixed traffic while a Gateway, a vLLM server and the database are stopped in turn. At the end, every answer that a client
         got must have exactly one row in the request log, with the same tokens, and memory must have stopped growing.

Real: the Gateways, PostgreSQL, the shared limits, the signals. Not real: vLLM is a mock that needs no GPU, and clients, mock and
Gateways share this one machine. So the numbers are about this software on this machine, and say nothing about a DGX.
"""
import argparse
import asyncio
from collections import Counter
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import random
import signal
import subprocess
import sys
import tempfile
from time import monotonic, time
from uuid import uuid4

import aiohttp
from aiohttp import web

from enginesim import quantile
from stress.gateway_stress import free_port, resources
from stress.ha_drill import ROOT, Fleet, until
from stress.postgres import Postgres
from twinloop.telemetry import read_log

TOKENS, ANSWER_S = 12, 1.2
RATES = (25, 50, 100, 200, 300, 400, 600, 800)
CROWDS = (500, 1000, 2000, 4000)
STEP_S = 12
SLOW_S, FAILED = 1.0, 0.01  # A step is carried if the first token takes less at p95 and fewer requests than this fail.
GROWTH_MIB = 32  # Allowed for the Gateway that is never stopped, after the first quarter of the soak.
TENANT = "steady"


def mock(port):
    """One vLLM stand-in. The body says how long an answer takes."""
    running = Counter()

    async def answer(request):
        body = await request.json()
        running["now"] += 1
        running["most"] = max(running["most"], running["now"])
        try:
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            for _ in range(TOKENS):
                await response.write(b'data: {"choices": [{"index": 0, "text": "x"}]}\n\n')
                await asyncio.sleep(body.get("answer_s", ANSWER_S) / TOKENS)
            await response.write(b'data: {"choices": [], "usage": {"prompt_tokens": 1, "completion_tokens": %d}}\n\ndata: [DONE]\n\n' % TOKENS)
            return response
        finally:
            running["now"] -= 1

    async def most(_):
        value, running["most"] = running["most"], running["now"]
        return web.json_response(value)
    app = web.Application()
    app.router.add_post("/v1/completions", answer)
    app.router.add_get("/health", lambda _: web.Response())
    app.router.add_get("/most", most)
    web.run_app(app, host="127.0.0.1", port=port, print=None, access_log=None, handler_cancellation=True, shutdown_timeout=0.1, backlog=4096)


async def ask(session, port, tenant=TENANT, answer_s=ANSWER_S, hang_up=False, wait_s=60):
    """Return (outcome, seconds to the first piece, trace)."""
    trace, began, first = str(uuid4()), monotonic(), None
    try:
        async with session.post(f"http://127.0.0.1:{port}/v1/completions", headers={"X-Group": tenant, "X-Trace-Id": trace},
                                json={"model": "m", "prompt": "x", "max_tokens": TOKENS, "stream": True, "answer_s": answer_s},
                                timeout=aiohttp.ClientTimeout(total=wait_s)) as reply:
            if reply.status != 200:
                return str(reply.status), None, trace
            await reply.content.readany()
            first = monotonic() - began
            if hang_up:
                reply.close()
                return "hung_up", first, trace
            return "ok" if b"[DONE]" in await reply.read() else "cut_off", first, trace
    except aiohttp.ClientConnectorError:
        return "not_connected", None, trace
    except (aiohttp.ClientError, TimeoutError, ConnectionError):
        return "cut_off" if first else "failed", first, trace


# --- one client process of `load` and `clients`

async def crowd(ports, rate, seconds, count, answer_s):
    """Send `rate` requests a second that do not wait for each other, or `count` within two seconds."""
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=0)) as session:
        tasks, began, source = [], monotonic(), random.Random(os.getpid())
        due = [began + 2 * i / count for i in range(count)] if count else []
        while not count and (not due or due[-1] < began + seconds):
            due.append((due[-1] if due else began) + source.expovariate(rate))
        for i, at in enumerate(due):
            if (pause := at - monotonic()) > 0:
                await asyncio.sleep(pause)
            tasks.append(asyncio.create_task(ask(session, ports[i % len(ports)], answer_s=answer_s, wait_s=60 + answer_s)))
        late = monotonic() - due[-1]
        found = await asyncio.gather(*tasks)
    print(json.dumps({"late_s": late, "outcomes": Counter(outcome for outcome, *_ in found), "first": [f for _, f, _ in found if f]}))


async def crowds(ports, processes=2, **options):
    """The same from several processes, because one Python client is slower than a Gateway."""
    command = [sys.executable, "-m", "stress.platform_test", "crowd", json.dumps({"ports": ports, **options})]
    children = [await asyncio.create_subprocess_exec(*command, cwd=ROOT, stdout=subprocess.PIPE) for _ in range(processes)]
    parts = [json.loads(out) for out, _ in await asyncio.gather(*(child.communicate() for child in children))]
    outcomes, first = sum((Counter(part["outcomes"]) for part in parts), Counter()), sum((part["first"] for part in parts), [])
    total = sum(outcomes.values())
    return {"requests": total, "outcomes": dict(outcomes), "failed": round(1 - outcomes["ok"] / total, 4),
            "first_token_p50_s": round(quantile(first, 0.5), 3) if first else None,
            "first_token_p95_s": round(quantile(first, 0.95), 3) if first else None, "client_late_s": round(max(p["late_s"] for p in parts), 2)}


# --- the platform

class Platform(Fleet):
    """Two Gateways that share limits in PostgreSQL, in front of two mock vLLM servers."""

    def __init__(self, folder):
        self.database = Postgres(folder / "postgres")
        self.database.create()
        self.database.start()
        self.mock_ports, self.mocks = [free_port(), free_port()], [None, None]
        super().__init__(folder, self.database.url, self.mock_ports)

    def start_mock(self, number):
        self.mocks[number] = subprocess.Popen([sys.executable, "-m", "stress.platform_test", "mock", str(self.mock_ports[number])], cwd=ROOT)

    async def most(self, session):
        """The most requests that the mock servers had at once since the last question."""
        return [await (await session.get(f"http://127.0.0.1:{port}/most")).json() for port in self.mock_ports]

    async def gauge(self, session, name):
        """All values of one metric, from both Gateways."""
        texts = [await (await session.get(f"http://127.0.0.1:{port}/metrics")).text() for port in self.ports]
        return [float(line.split()[-1]) for text in texts for line in text.splitlines() if line.startswith(name + "{")]

    async def idle(self, session):
        """No request is left over in a Gateway."""
        return not any(await self.gauge(session, "gateway_inflight"))


@asynccontextmanager
async def platform():
    with tempfile.TemporaryDirectory(prefix="platform-") as name:
        os.chmod(name, 0o755)
        folder = Path(name)
        (folder / "postgres").mkdir()
        fleet = Platform(folder)
        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=0)) as session:
            for number in range(2):
                fleet.start_mock(number)
                await fleet.start(number)
            watcher = asyncio.create_task(fleet.watch(session))
            try:
                async def ready():
                    return all(fleet.ready) and await fleet.shared(session) == 2
                if await until(ready, 30) is None:
                    raise SystemExit("The platform did not start: " + (folder / "gateway-0.log").read_text())
                yield fleet, session
            finally:
                watcher.cancel()
                for process in fleet.processes:
                    if process.returncode is None:
                        process.kill()
                        await process.wait()
                for process in fleet.mocks:
                    process.kill()
                    process.wait()
                with suppress(Exception):
                    fleet.database.kill()


async def load(_args):
    report = {}
    async with platform() as (fleet, session):
        for name, ports in (("no_gateway", fleet.mock_ports), ("one_gateway", fleet.ports[:1]), ("two_gateways", fleet.ports)):
            report[name] = {"steps": []}
            for rate in RATES:
                step = {"rate": rate, **await crowds(ports, rate=rate / 2, seconds=STEP_S, count=0, answer_s=ANSWER_S)}
                step["carried"] = step["failed"] < FAILED and (step["first_token_p95_s"] or 99) < SLOW_S and step["client_late_s"] < 1
                report[name]["steps"].append(step)
                print(name, json.dumps(step), flush=True)
                await until(lambda: fleet.idle(session), 30)
                if not step["carried"]:
                    break
            report[name]["carried_per_s"] = max((step["rate"] for step in report[name]["steps"] if step["carried"]), default=0)
        report["gateways"] = [resources(process.pid) for process in fleet.processes]
        problems = [] if report["one_gateway"]["carried_per_s"] >= RATES[0] else ["one Gateway does not carry the first step"]
        if await until(lambda: fleet.idle(session), 30) is None:
            problems.append("requests are left over in a Gateway")
    return report, problems


async def clients(_args):
    report, problems = {"crowds": []}, []
    async with platform() as (fleet, session):
        await crowds(fleet.ports, rate=0, seconds=0, count=100, answer_s=1)  # Opens the connections to the database.
        await asyncio.sleep(20)
        base = [resources(process.pid) for process in fleet.processes]
        for count in CROWDS:
            await fleet.most(session)
            running = asyncio.create_task(crowds(fleet.ports, rate=0, seconds=0, count=count // 2, answer_s=20))
            await asyncio.sleep(14)
            during = [resources(process.pid) for process in fleet.processes]
            step = {"clients": count, **await running, "at_once": sum(await fleet.most(session))}
            step["kib_per_client"] = round(1024 * sum(d["rss_mib"] - b["rss_mib"] for d, b in zip(during, base)) / count)
            step["idle_after_s"] = await until(lambda: fleet.idle(session), 30)
            report["crowds"].append(step)
            print(json.dumps(step), flush=True)
            if step["failed"] or step["at_once"] < count or step["idle_after_s"] is None:
                problems.append(f"{count} clients: {step['outcomes']}, {step['at_once']} at once, idle after {step['idle_after_s']} s")
        await asyncio.sleep(20)  # Idle connections to vLLM are kept for 15 s.
        after = [resources(process.pid) for process in fleet.processes]
        report["open_files"] = {"before": [b["fds"] for b in base], "after": [a["fds"] for a in after]}
        if any(a["fds"] > b["fds"] + 20 for a, b in zip(after, base)):
            problems.append(f"files stay open: {report['open_files']}")
    return report, problems


class Books:
    """What clients saw, compared with what the Gateways wrote down."""

    def __init__(self, logs):
        self.logs, self.read = logs, [0, 0]
        self.early = []  # Rows whose client has not said yet what it saw. The Gateway is often a moment faster.
        self.open, self.results, self.wrong, self.kills, self.lost = {}, Counter(), Counter(), [], 0
        self.tokens = Counter()  # by UTC day, from the rows of the tenant with a budget

    def saw(self, trace, port, began, outcome):
        self.results[outcome] += 1
        if outcome not in ("not_connected",):  # Never reached a Gateway.
            self.open[trace] = (port, began, time(), outcome)

    def match(self, row):
        """Compare a row with what its client saw. False if no client has said anything about it yet."""
        seen = self.open.pop(row["trace_id"], None)
        if seen is not None and (seen[3] == "ok") != (row["status"] == "ok" and row["output_tokens"] == TOKENS) and seen[3] != "hung_up":
            self.wrong["row_differs"] += 1
        return seen is not None

    def compare(self, final=False):
        self.early = [row for row in self.early if not self.match(row)]
        for number, path in enumerate(self.logs):
            with path.open("rb") as stream:
                stream.seek(self.read[number])
                data = stream.read()
            data = data[:data.rfind(b"\n") + 1]
            self.read[number] += len(data)
            for line in data.splitlines():
                try:
                    row = json.loads(line)
                except ValueError:  # The row that a killed Gateway was writing.
                    self.wrong["unreadable"] += 1
                    continue
                if row["group"] == TENANT:
                    day = datetime.fromtimestamp(row["ts_start"], timezone.utc).date()
                    self.tokens[day] += (row["prompt_tokens"] or 0) + (row["output_tokens"] or 0)
                if not self.match(row):
                    self.early.append(row)
        for trace, (port, began, ended, _) in list(self.open.items()):
            if final or time() - ended > 30:
                del self.open[trace]
                # A Gateway that is killed takes the rows of its running requests along.
                if any(port == dead and began <= at <= ended + 1 for dead, at in self.kills):
                    self.lost += 1
                else:
                    self.wrong["no_row"] += 1
        if final and self.early:
            self.wrong["row_twice_or_unknown"] += len(self.early)


async def soak(args):
    random.seed(1)
    seconds, trouble, samples = args.minutes * 60, [], []
    async with platform() as (fleet, session):
        books, began, stop = Books([fleet.folder / f"requests-{n}.jsonl" for n in range(2)]), monotonic(), asyncio.Event()

        async def client(tenant, hang_ups):
            while not stop.is_set():
                ready = [port for port, up in zip(fleet.ports, fleet.ready) if up] or fleet.ports
                port, at = random.choice(ready), time()
                outcome, _, trace = await ask(session, port, tenant, hang_up=random.random() < hang_ups)
                books.saw(trace, port, at, outcome)
                await asyncio.sleep(0.3 if outcome not in ("ok", "hung_up") else random.uniform(0, 0.2))

        async def gateway():
            """The other Gateway is never stopped: it has to show whether memory grows."""
            books.kills.append((fleet.ports[0], time()))
            fleet.processes[0].kill()
            await fleet.processes[0].wait()
            fleet.ready[0] = False
            await fleet.start(0)

        async def model():
            fleet.mocks[1].kill()
            fleet.mocks[1].wait()
            await asyncio.sleep(5)
            fleet.start_mock(1)

        async def database():
            await asyncio.to_thread(fleet.database.kill)
            await asyncio.sleep(5)
            await asyncio.to_thread(fleet.database.start)

        async def silent():
            """Connections stay open and nothing answers."""
            fleet.database.signal(signal.SIGSTOP)
            await asyncio.sleep(5)
            fleet.database.signal(signal.SIGCONT)

        async def recovered():
            return all(fleet.ready) and await fleet.shared(session) == 2 and all(await fleet.gauge(session, "gateway_replica_up"))

        async def break_things():
            steps, every = (gateway, model, database, silent), max(20.0, seconds / 40)
            while monotonic() - began < seconds - 30:
                await asyncio.sleep(every)
                step = steps[len(trouble) % len(steps)]
                await step()
                trouble.append({"what": step.__name__, "at_s": round(monotonic() - began), "healthy_again_after_s": await until(recovered, 60)})

        async def sample():
            while True:
                samples.append({"at_s": monotonic() - began, **resources(fleet.processes[1].pid)})
                await asyncio.sleep(min(30, seconds / 60))
        breaking, sampling = asyncio.create_task(break_things()), asyncio.create_task(sample())
        work = [asyncio.create_task(client(TENANT, 0.1)) for _ in range(12)] + [asyncio.create_task(client("capped", 0)) for _ in range(12)]
        while monotonic() - began < seconds:
            await asyncio.sleep(min(10, seconds / 10))
            for task in (breaking, sampling, *work):
                if task.done():
                    task.result()  # Raises what went wrong in the test itself.
            if len(books.open) > 2000:
                books.compare()
        stop.set()
        await asyncio.gather(*work)
        await asyncio.wait_for(breaking, 120)
        sampling.cancel()
        left_over = await until(lambda: fleet.idle(session), 30) is None
        await asyncio.sleep(3)  # The Gateways report the last tokens to the database.
        books.compare(final=True)
        counted = int(await asyncio.to_thread(fleet.database.query, f"SELECT coalesce(max(used), 0) FROM gateway_tenants WHERE tenant = '{TENANT}'"))
        holes = Counter(hole.why.lstrip("0123456789 ") for hole in read_log(books.logs)[1])
    late = [row for row in samples if row["at_s"] > seconds / 4]
    half = len(late) // 2
    grown = sum(r["rss_mib"] for r in late[half:]) / (len(late) - half) - sum(r["rss_mib"] for r in late[:half]) / half
    today = books.tokens[datetime.now(timezone.utc).date()]
    report = {"minutes": args.minutes, "requests": sum(books.results.values()), "outcomes": dict(books.results), "trouble": trouble,
              "rows_lost_with_a_killed_gateway": books.lost, "rows_wrong": dict(books.wrong), "holes_that_the_twin_sees": dict(holes),
              "tokens_today": {"in_the_logs": today, "in_the_database": counted},
              "surviving_gateway": {"rss_mib_first": round(late[0]["rss_mib"], 1), "rss_mib_last": round(late[-1]["rss_mib"], 1),
                                    "rss_mib_grown_between_halves": round(grown, 1), "fds": [late[0]["fds"], late[-1]["fds"]]}}
    problems = [f"{count} rows: {what}" for what, count in books.wrong.items() if what != "unreadable" or count > len(books.kills)]
    problems += [f"{t['what']} at {t['at_s']} s: not healthy again after 60 s" for t in trouble if t["healthy_again_after_s"] is None]
    if grown > GROWTH_MIB:
        problems.append(f"memory grew by {grown:.0f} MiB")
    if left_over:
        problems.append("requests are left over in a Gateway")
    # A lost row was charged at admission, so the database may be above the logs by those, and never below them.
    if not today <= counted <= today + (books.lost + 24 * len(trouble)) * (TOKENS + 1):
        problems.append(f"the database counts {counted} tokens and the logs {today}")
    return report, problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("part", choices=("load", "clients", "soak"))
    parser.add_argument("--minutes", type=float, default=10, help="length of the soak")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    report, problems = asyncio.run({"load": load, "clients": clients, "soak": soak}[args.part](args))
    text = json.dumps({"passed": not problems, "problems": problems, "simulated": True, "part": args.part, "cpus": os.cpu_count(), **report}, indent=1)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)
    print("\n".join(problems) or "PASS")
    return 1 if problems else 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["mock"]:
        mock(int(sys.argv[2]))
    elif sys.argv[1:2] == ["crowd"]:
        asyncio.run(crowd(**json.loads(sys.argv[2])))
    else:
        raise SystemExit(main())
