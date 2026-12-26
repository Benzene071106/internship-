"""The fault scorecard on real vLLM and a real GPU. Plan and pass marks: docs/scorecard_gpu.md.

    python -m stress.scorecard_gpu --out ~/sweeps/scorecard-gpu-<commit>              # needs an idle GPU
    python -m stress.scorecard_gpu --functional --out ~/sweeps/functional-scorecard-<commit>   # beside another tenant
    python -m stress.scorecard_gpu --rehearse --scale 0.05 --out /tmp/rehearsal       # laptop, scores nothing

It starts its own vLLM through b200/full_sweep.sh, and its own Gateway, GPU exporter, Prometheus, Alertmanager, notifier
and probe on free loopback ports. It stops, pauses and kills only processes that it started.
"""
import argparse
import asyncio
from dataclasses import dataclass
import json
import os
from pathlib import Path
import random
import shutil
import signal
import subprocess
import sys
from time import time

import aiohttp
import yaml

from b200.functional_mode import settings as functional_settings, usable_seconds
from b200.loadtest import parse_kv_cache_tokens
from b200.night_queue import MODEL
from incidents.notify import FileChannel, IncidentBook, Notifier, create_app as notifier_app
from monitoring.probe import Probe
from scripts.drills import port
from stress.scorecard import GRACE_S, ROOT, TENANTS, WARM_UP_S, Event, Lane, Server, markdown, score

QUIET, FAULT = 200, 360  # Recovery after a harmless event and after a fault.
EVENTS = (
    Event("quiet", "none", 240, QUIET), Event("tenant-over-cap", "none", 240, QUIET),
    Event("clients-give-up", "none", 240, QUIET), Event("traffic-triples", "none", 240, QUIET),
    Event("gateway-crash", "page", 300, FAULT), Event("gpu-exporter-dies", "ticket", 480, QUIET),
    Event("tenant-floods-the-gpu", "page", 600, FAULT), Event("engine-hangs", "page", 300, FAULT),
    Event("vllm-crash", "page", 300, QUIET),
)
FLOOD = (1024, 64)  # Prompt and output tokens of a flooding request.
FLOOD_LOAD = 1.25  # Requests in flight, as a share of what fits in the KV cache.
START_S = 1350


def plan(seed):
    """Seed 1 is the plan of docs/scorecard_gpu.md. Another seed gives new arrival times and another order. The quiet part
    stays first, and the vLLM crash last, because nothing starts vLLM again."""
    middle = list(EVENTS[1:-1])
    if seed != 1:
        random.Random(seed).shuffle(middle)
    return EVENTS[0], *middle, EVENTS[-1]


def descendants(pid):
    """Every living child, grandchild and so on of `pid` (Linux)."""
    parents = {}
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = stat.read_text().rpartition(")")[2].split()
        except OSError:
            continue
        parents.setdefault(int(fields[1]), []).append(int(stat.parent.name))
    found = []
    queue = [pid]
    while queue:
        children = parents.get(queue.pop(), [])
        found += children
        queue += children
    return found


@dataclass
class Program:
    """A process of ours on a fixed port. It can be killed and started again."""
    name: str
    folder: Path
    command: object  # port -> arguments
    env: dict

    def __post_init__(self):
        self.port, self.child = port(), None

    @property
    def address(self):
        return f"127.0.0.1:{self.port}"

    async def start(self):
        with (self.folder / f"{self.name}.log").open("ab") as log:
            self.child = await asyncio.create_subprocess_exec(*map(str, self.command(self.port)), cwd=ROOT, stdout=log, stderr=log,
                                                              env={**os.environ, **self.env})

    async def stop(self, kill=False):
        child, self.child = self.child, None
        if child is not None and child.returncode is None:
            child.kill() if kill else child.terminate()
            await child.wait()


class Vllm:
    """The reviewed launcher, with its own GPU gate."""

    def __init__(self, folder, launcher, env):
        self.folder, self.launcher, self.env = folder, launcher, env
        self.port, self.paused, self.child = port(), [], None

    @property
    def address(self):
        return f"127.0.0.1:{self.port}"

    async def start(self):
        env = {name: value for name, value in os.environ.items() if name not in ("FORCE", "DRY_RUN", "DRY_GPU_MEMORY_LIMIT_MIB")}
        env.update(self.env, OUT=str(self.folder), PORT=str(self.port), MODEL=MODEL, QUEUE_SERVER_ONLY="1", GATEWAY_ACCEPTANCE="0")
        with (self.folder.parent / "launcher.log").open("wb") as log:
            self.child = await asyncio.create_subprocess_exec(*self.launcher, cwd=ROOT, stdout=log, stderr=log, env=env)
        ready, deadline = self.folder / "queue-server.ready", time() + START_S
        while not (ready.is_file() and ready.stat().st_size):
            if self.child.returncode is not None or time() > deadline:
                raise RuntimeError(f"vLLM did not start: see {self.folder.parent / 'launcher.log'}")
            await asyncio.sleep(1)
        lines = ready.read_text(encoding="utf-8").splitlines()
        self.pid = int(lines[2])
        self.kv_tokens = parse_kv_cache_tokens(lines[5])
        if not self.kv_tokens:
            raise RuntimeError("vLLM did not report its KV cache size")

    def pause(self):
        """Stop the engine but not the API server, as in a GPU hang: /health and /metrics still answer."""
        self.paused = descendants(self.pid) or [self.pid]
        for pid in self.paused:
            os.kill(pid, signal.SIGSTOP)

    def resume(self):
        paused, self.paused = self.paused, []
        for pid in paused:
            try:
                os.kill(pid, signal.SIGCONT)
            except ProcessLookupError:
                pass

    def crash(self):
        os.killpg(self.pid, signal.SIGKILL)  # full_sweep.sh gives vLLM a process group of its own.

    async def stop(self):
        self.resume()
        if self.child is not None and self.child.returncode is None:
            self.child.terminate()  # The launcher then stops vLLM.
            await self.child.wait()


class GpuLane(Lane):
    gateway_settings = {}  # what a test wants on top of configs/gateway.yaml

    def __init__(self, folder, launcher, env, exporter):
        super().__init__(folder, seed=1)
        self.launcher, self.env, self.exporter_command = launcher, env, exporter
        self.health = {}

    async def start(self, stack, prometheus, alertmanager):
        server = self.folder / "server" / "start-01"  # Functional mode insists on this layout.
        server.parent.mkdir(parents=True)
        self.random = random.Random(self.seed)
        self.client = await stack.enter_async_context(aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=0)))
        self.vllm = Vllm(server, self.launcher, self.env)
        stack.push_async_callback(self.vllm.stop)
        print("starting vLLM", flush=True)
        await self.vllm.start()
        print(f"vLLM is ready with {self.vllm.kv_tokens} KV tokens", flush=True)

        settings = yaml.safe_load((ROOT / "configs/gateway.yaml").read_text(encoding="utf-8"))
        self.gateway = Program("gateway", self.folder, lambda _: (
            sys.executable, "-m", "gateway", "--config", self.folder / "gateway.yaml"), {})
        settings.update(auth="off", upstream_url=f"http://{self.vllm.address}", port=self.gateway.port, group_limits={"batch": 2},
                        log_path=str(self.folder / "gateway.jsonl"), slos_path=str(ROOT / "configs/slos.yaml"),
                        **self.gateway_settings)
        (self.folder / "gateway.yaml").write_text(json.dumps(settings), encoding="utf-8")
        self.exporter = Program("exporter", self.folder, self.exporter_command, {})
        self.exporter.env = {"NVML_EXPORTER_PORT": str(self.exporter.port)}
        self.notifications = self.folder / "notifications.jsonl"
        book = IncidentBook(postmortems=self.folder / "postmortems", state=self.folder / "incidents.sqlite")
        notifier = Server(lambda: notifier_app(Notifier([FileChannel(self.notifications)], book, max_per_minute=1000)))
        probe = Server(lambda: Probe(f"http://{self.gateway.address}", model=MODEL).app())
        for program in (self.gateway, self.exporter, notifier, probe):
            await program.start()
            stack.push_async_callback(program.stop)
        await self.watch(stack, prometheus, alertmanager, notifier, {
            "gateway": [self.gateway], "vllm": [self.vllm], "nvml": [self.exporter], "notifier": [notifier], "probe": [probe]})

    async def request(self, tenant, seconds=0, wait=30.0, shape=(64, 32), **_):
        start, (prompt, output) = time(), shape
        body = {"model": MODEL, "prompt": [self.random.randrange(1000, 30000) for _ in range(prompt)], "max_tokens": output,
                "min_tokens": output, "ignore_eos": True, "temperature": 0, "stream": True}
        try:
            async with self.client.post(f"http://{self.gateway.address}/v1/completions", headers={"X-Group": tenant}, json=body,
                                        timeout=aiohttp.ClientTimeout(total=wait)) as reply:
                complete = b"[DONE]" in await reply.read()
                status = reply.status if reply.status != 200 or complete else None
        except (aiohttp.ClientError, TimeoutError):
            status = None
        self.outcomes.append((start, tenant, status))

    async def inject(self, event):
        before = [status for start, tenant, status in self.outcomes if start > time() - 60 and tenant in TENANTS]
        self.health[event.name] = {"requests": len(before), "ok": sum(status == 200 for status in before)}
        name, loop = event.name, asyncio.get_running_loop()
        end = loop.time() + event.seconds

        def remaining():
            return max(0, end - loop.time())

        async def flooder():
            while remaining():
                await self.request("research", wait=600, shape=FLOOD)
        extra = []
        try:
            if name == "tenant-over-cap":
                while remaining():
                    await asyncio.gather(*(self.request("batch") for _ in range(20)), asyncio.sleep(1))
            elif name == "clients-give-up":
                self.patience = 0.5
            elif name == "traffic-triples":
                self.rate = 3.0
            elif name == "gateway-crash":
                await self.gateway.stop(kill=True)
            elif name == "gpu-exporter-dies":
                await self.exporter.stop(kill=True)
            elif name == "tenant-floods-the-gpu":
                level = max(2, round(FLOOD_LOAD * self.vllm.kv_tokens / sum(FLOOD)))
                extra = [asyncio.create_task(flooder()) for _ in range(level)]
                print(f"flooding with {level} requests in flight", flush=True)
            elif name == "engine-hangs":
                self.vllm.pause()
                print(f"paused processes {self.vllm.paused}", flush=True)
            elif name == "vllm-crash":
                self.vllm.crash()
            await asyncio.sleep(remaining())
        finally:
            self.vllm.resume()
            for task in extra:
                task.cancel()
            await asyncio.gather(*extra, return_exceptions=True)
        self.rate, self.patience = 1.0, 1.0
        for program in (self.gateway, self.exporter):
            if program.child is None:
                await program.start()


def gate(functional):
    """Refuse a busy GPU before anything starts. full_sweep.sh checks the memory again."""
    for _ in range(3):
        used, total, busy = map(int, subprocess.run(
            ["nvidia-smi", "-i", "0", "--query-gpu=memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10, check=True).stdout.split(","))
        enough = total - used >= 90000 if functional else used <= int(os.environ.get("SHARED_BASELINE_MIB") or 1648) + 400
        if not enough or busy >= 30:
            raise SystemExit(f"GPU gate refused: {used} MiB used, {busy}% busy")
    return {"memory_used_mib": used, "utilization_percent": busy}


async def main(args):
    # `kill <PID>` must also resume and stop our vLLM, not leave it paused on the GPU.
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    planned = WARM_UP_S + sum(event.seconds + event.recovery for event in EVENTS)
    env, launcher = {}, ("bash", "b200/full_sweep.sh")
    exporter = lambda _: (sys.executable, "-m", "exporter.nvml_exporter")  # noqa: E731
    if args.rehearse:
        launcher = (sys.executable, "-m", "stress.fake_vllm")
        exporter = lambda port: (sys.executable, "-c",  # noqa: E731
                                 "import time; from prometheus_client import Gauge, start_http_server;"
                                 f"Gauge('nvml_gpu_readable', 'x').set(1); start_http_server({port}, '127.0.0.1'); time.sleep(1e6)")
        before = None
    else:
        if args.functional:
            if "functional-" not in args.out.name:
                raise SystemExit("in functional mode the name of --out must start with functional-")
            functional_settings(os.environ)
            if usable_seconds(10 ** 6) < planned + START_S:
                raise SystemExit("too late: functional runs must end by 17:30")
            env = {"FUNCTIONAL": "1"}
        before = gate(args.functional)
    args.out = args.out.resolve()
    folder = args.out
    if args.seed != 1:  # From scripts/holiday.sh: every start gets a folder of its own, and result.json says that it is complete.
        args.out /= f"run-{int(time())}"
    lane = GpuLane(args.out, launcher, env, exporter)
    lane.seed = args.seed
    result = await lane.run(plan(args.seed), args.prometheus, args.alertmanager, args.scale)
    scored, events, stray = score([result], GRACE_S * args.scale)
    sick = [name for name, seen in lane.health.items() if name != "quiet" and seen["ok"] < 0.95 * max(1, seen["requests"])]
    scored.update(scale=args.scale, functional=args.functional, rehearsal=args.rehearse, unhealthy_before=sick)
    if args.scale != 1 or args.rehearse:
        scored["valid"], scored["verdict"] = False, "NOT SCORED"
    elif sick:
        scored["valid"] = False
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    (args.out / "gpu.json").write_text(json.dumps({
        "result": scored, "commit": commit, "gpu_before": before, "kv_tokens": lane.vllm.kv_tokens, "health_before": lane.health,
        "events": events, "outside_events": stray, "lanes": [result]}, indent=1) + "\n", encoding="utf-8")
    text = markdown(scored, events, stray) + (f"\nNot healthy before: {', '.join(sick)}\n" if sick else "")
    (args.out / "gpu.md").write_text(text, encoding="utf-8")
    if folder != args.out:
        (folder / "result.json").write_text(json.dumps({"folder": args.out.name, "commit": commit, **scored}) + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--functional", action="store_true", help="use the shared-GPU gate: 90 GB free, less KV cache, no performance claims")
    parser.add_argument("--rehearse", action="store_true", help="use a stand-in for vLLM and the GPU")
    parser.add_argument("--scale", type=float, default=1.0)
    parser.add_argument("--seed", type=int, default=1, help="another seed gives new arrival times and another order of the events")
    parser.add_argument("--resume", action="store_true", help="accepted from the runner; a stopped run starts from the beginning")
    parser.add_argument("--prometheus", default=shutil.which("prometheus") or shutil.which("prometheus", path=str(Path.home() / "opt/bin")))
    parser.add_argument("--alertmanager", default=shutil.which("alertmanager") or shutil.which("alertmanager", path=str(Path.home() / "opt/bin")))
    options = parser.parse_args()
    if not options.prometheus or not options.alertmanager:
        parser.error("Prometheus and Alertmanager are required: bash monitoring/install_prometheus.sh")
    if options.functional and options.rehearse:
        parser.error("choose --functional or --rehearse")
    asyncio.run(main(options))
