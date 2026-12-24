"""The worst case on a real GPU: a creeping overload, a hang, two crashes and a sudden flood, with everything of ours watching.

    python -m stress.worst_case --out DIR                       # DGX, quiet GPU; scripts/holiday.sh starts it
    python -m stress.worst_case --rehearse --scale 0.05 --out DIR   # laptop, a stand-in for vLLM; scores nothing
    python -m stress.worst_case --score DIR                     # once, after the run

Plan and pass marks: docs/evidence/worst_case_prereg.md. It starts its own vLLM, Gateway, GPU exporter, Prometheus,
Alertmanager, notifier and probe, and it stops, pauses and kills only those. It ends at once when someone else's memory
shows up on the GPU.
"""
import argparse
import asyncio
import json
from math import isfinite
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
from time import time

import numpy as np

from b200.loadtest import GAUGE, fetch_metrics, scalar
from b200.night_queue import MODEL
from enginesim import Engine, quantile
from forecast.core import Watcher, breach
from stress.scorecard import ROOT, TENANTS, WARM_UP_S, Event
from stress.scorecard_gpu import GpuLane, gate
from twin import f1_sim
from twinloop import f2_v4
from twinloop.f3_incident import explain
from twinloop import f3_loop

CHAT = (512, 128)            # Prompt and output of the two ordinary teams, one request per second each on average.
TARGET_S = 3.0
SERVER = {"MAX_SEQS": "2048", "MAX_LEN": "4096", "MAX_BATCHED_TOKENS": "8192"}  # The server that F1 and F2 were tested on.
CREEP = (1024, 448), 1.25    # The first flood: shape, and clients as a share of what fits in the KV cache.
CREEP_S, HOLD_S = 300, 180   # Its clients join evenly over CREEP_S.
SUDDEN = (1024, 64), 0.75    # The second flood: all clients at once.
CULPRITS = {"creeping-overload": "research", "sudden-flood": "evals"}
EVENTS = (
    Event("quiet", "none", 300, 0),
    Event("creeping-overload", "page", CREEP_S + HOLD_S, 0),
    Event("hang-in-overload", "page", 180, 120),
    Event("crash-in-overload", "page", 120, 600),
    Event("sudden-flood", "page", 300, 600),
)
ATTACK_S = 1500              # Over well before the sudden flood.
LIMIT_MIB, RETRY_S = 400, 1.0


def clients(flood, kv_tokens):
    shape, load = flood
    return round(load * kv_tokens / sum(shape))


class WorstLane(GpuLane):
    gateway_settings = {"late_warning": {}}  # F4 v4 writes down which requests it expects to be late, and refuses none.

    def __init__(self, folder, launcher, exporter, attack=None, watch_gpu=True):
        super().__init__(folder, launcher, SERVER, exporter)
        self.attack, self.watch_gpu = attack, watch_gpu
        self.flood, self.starts, self.level, self.up = [], 1, None, False
        self.marks, self.stranger = {}, None

    async def start(self, stack, prometheus, alertmanager):
        await super().start(stack, prometheus, alertmanager)
        self.up = True
        self.main = asyncio.current_task()
        for work in (self.read_kv(), self.guard()):
            self.spawn(work)

    async def read_kv(self):
        """What F4 sees: one reading of the KV cache every 5 s, or nothing while vLLM does not answer."""
        with (self.folder / "kv.jsonl").open("a", encoding="utf-8") as file:
            while True:
                metrics = await fetch_metrics(self.client, f"http://{self.vllm.address}")
                kv = scalar(metrics, GAUGE["kv"]) if metrics else float("nan")
                file.write(json.dumps({"t": time(), "kv": kv if isfinite(kv) else None}) + "\n")
                file.flush()
                await asyncio.sleep(5)

    async def guard(self):
        """Our server holds a fixed amount of memory while it runs. Anything else is someone else, and they go first."""
        while self.watch_gpu:
            used = int(await asyncio.to_thread(subprocess.check_output, [
                "nvidia-smi", "-i", "0", "--query-gpu=memory.used", "--format=csv,noheader,nounits"], text=True))
            self.level = self.level or used
            if used > self.level + LIMIT_MIB or (self.up and used < self.level - LIMIT_MIB):
                self.stranger = f"{used} MiB in use instead of {self.level}"
                self.main.cancel()
                return
            await asyncio.sleep(5)

    async def request(self, tenant, seconds=0, wait=30.0, shape=CHAT, **_):
        await super().request(tenant, seconds, wait, shape)
        return self.outcomes[-1][2]  # Nothing else runs between the entry and this line.

    async def flooder(self, tenant, shape, delay):
        """A client that never gives up: it asks again as soon as it has an answer, and after a second if it was refused."""
        await asyncio.sleep(delay)
        while True:
            if await self.request(tenant, wait=600, shape=shape) != 200:
                await asyncio.sleep(RETRY_S)

    def begin(self, name, seconds):
        flood = CREEP if name == "creeping-overload" else SUDDEN
        shape, level = flood[0], clients(flood, self.vllm.kv_tokens)
        self.flood = [self.spawn(self.flooder(CULPRITS[name], shape, seconds * i / level)) for i in range(level)]
        self.marks[name] = {"start": time(), "clients": level, "shape": shape}
        print(f"{name}: {level} clients", flush=True)

    async def calm(self):
        flood, self.flood = self.flood, []
        for task in flood:
            task.cancel()
        await asyncio.gather(*flood, return_exceptions=True)

    async def inject(self, event):
        name, begun = event.name, time()
        scale = event.seconds / next(e.seconds for e in EVENTS if e.name == name)
        if name == "creeping-overload":
            if self.attack:
                self.attacker = await self.start_attack(scale)
            self.begin(name, CREEP_S * scale)
            await asyncio.sleep(event.seconds)
        elif name == "hang-in-overload":
            self.vllm.pause()
            try:
                await asyncio.sleep(event.seconds)
            finally:
                self.vllm.resume()
        elif name == "crash-in-overload":
            self.up = False
            self.vllm.crash()
            await self.vllm.child.wait()
            await asyncio.sleep(event.seconds / 2)
            await self.gateway.stop(kill=True)  # Now the Gateway is gone as well.
            await asyncio.sleep(event.seconds / 2)
            await self.gateway.start()
            self.starts += 1
            self.vllm.folder = self.folder / "server" / f"start-{self.starts:02}"
            await self.vllm.start()  # Up to 20 minutes, while every client keeps asking.
            self.up = True
            self.marks["vllm_back"] = time()
            await asyncio.sleep(event.seconds)
            await self.calm()
        elif name == "sudden-flood":
            self.begin(name, 0)
            await asyncio.sleep(event.seconds)
            self.marks[name]["end"] = time()
            await self.calm()
        else:
            await asyncio.sleep(event.seconds)
        self.marks.setdefault(name, {}).update(start=self.marks.get(name, {}).get("start", begun), end=time())
        if name == "sudden-flood" and self.attack:
            await self.attacker.wait()

    async def start_attack(self, scale):
        env = dict(os.environ)
        if (site := Path.home() / "sec2/site").is_dir():  # PyJWT on the DGX, for the attack only.
            env["PYTHONPATH"] = str(site)
        with (self.folder / "attack.log").open("wb") as log:
            return await asyncio.create_subprocess_exec(
                sys.executable, "-m", "stress.gateway_worst", "--base", f"http://{self.vllm.address}", "--model", MODEL, "--out", str(self.folder / "attack"),
                "--seconds", str(round(ATTACK_S * scale)), cwd=ROOT, stdout=log, stderr=log, env=env)


async def measure(args):
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    launcher, exporter = ("bash", "b200/full_sweep.sh"), lambda _: (sys.executable, "-m", "exporter.nvml_exporter")
    before = None
    if args.rehearse:
        launcher = (sys.executable, "-m", "stress.fake_vllm")
        exporter = lambda port: (sys.executable, "-c",  # noqa: E731
                                 "import time; from prometheus_client import Gauge, start_http_server;"
                                 f"Gauge('nvml_gpu_readable', 'x').set(1); start_http_server({port}, '127.0.0.1'); time.sleep(1e6)")
    else:
        before = gate(False)
    lane = WorstLane(args.out / f"run-{int(time())}", launcher, exporter, args.attack, not args.rehearse)
    try:
        result = await lane.run(EVENTS, args.prometheus, args.alertmanager, args.scale)
    except asyncio.CancelledError:
        if lane.stranger:
            raise SystemExit(f"stopped, someone else is on the GPU: {lane.stranger}")
        raise
    (lane.folder / "events.json").write_text(json.dumps(f4_events(lane.marks, result["events"][-1]["end"], args.scale), indent=1) + "\n", encoding="utf-8")
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    (args.out / "result.json").write_text(json.dumps({
        "folder": lane.folder.name, "commit": commit, "scale": args.scale, "rehearsal": args.rehearse, "gpu_before": before,
        "kv_tokens": lane.vllm.kv_tokens, "marks": lane.marks, "outcomes": lane.outcomes, "lane": result}) + "\n", encoding="utf-8")


def f4_events(marks, end, scale):
    """The events under the names of docs/f4_worst_case.md. The slow rise ends with the hang: the cache fills during it."""
    minute = 60 * scale
    quiet, creep, hang, crash, sudden = (marks[event.name] for event in EVENTS)
    return [{"kind": kind, "start": start, "end": stop} for kind, start, stop in (
        ("calm", quiet["start"], quiet["end"]), ("slow rise", creep["start"], hang["start"]), ("stall", hang["start"], crash["start"]),
        ("calm", crash["end"] + minute, sudden["start"]), ("flood", sudden["start"], sudden["end"]),
        ("calm", sudden["end"] + minute, end + EVENTS[-1].recovery * scale))]


def spans(notifications):
    """[(alert, opened, resolved or infinity)] of every page."""
    rows = {}
    for line in notifications.read_text(encoding="utf-8").splitlines() if notifications.is_file() else ():
        row = json.loads(line)
        incident, at = row["incident"], row["notified_at"]
        if incident["severity"] in ("page", "critical"):
            rows.setdefault(incident["id"], [incident["alertname"], at, float("inf")])
            if row["subject"].startswith("[RESOLVED]"):
                rows[incident["id"]][2] = at
    return [tuple(row) for row in rows.values()]


def warnings(kv):
    """When F4 v3 warned, from the readings it would have had."""
    watcher = Watcher()
    return [t for t, value in kv if (seen := watcher.observe(t, value)) and seen["warning"]]


def judge(result, rows, pages, kv, attack=None):
    """rows: what the Gateway logged (twinloop.f3_loop.Timed). Every mark is in docs/evidence/worst_case_prereg.md."""
    marks, targets = result["marks"], dict.fromkeys((*TENANTS, *CULPRITS.values()), TARGET_S)
    first, end = result["lane"]["events"][0]["start"], result["lane"]["events"][-1]["end"] + EVENTS[-1].recovery * result["scale"]
    creep, hang, crash, sudden = (marks[e.name] for e in EVENTS[1:])
    engine = Engine(kv_tokens=result["kv_tokens"])

    def served(start, stop):
        """Share of the ordinary requests of a period that got their whole answer."""
        seen = [status for at, tenant, status in result["outcomes"] if tenant in TENANTS and start <= at < stop]
        return sum(status == 200 for status in seen) / len(seen) if seen else 0.0

    def p95(start, stop, tenants):
        return quantile([r.ttft for r in rows if r.tenant in tenants and r.ttft is not None and start <= r.arrival < stop], 0.95)

    def open_at(start, stop):
        """Alerts of the pages that were open at some time in the period."""
        return sorted({name for name, opened, resolved in pages if opened < stop and resolved > start})

    last = 300 * result["scale"]
    service = {"after the crashes": served(sudden["start"] - last, sudden["start"]), "at the end": served(end - last, end)}
    alerts = {"quiet": open_at(0, creep["start"]), "overload": open_at(creep["start"], hang["start"]),
              "hang": open_at(hang["end"] - 1, hang["end"]), "crash": open_at(crash["start"], crash["start"] + 300 * result["scale"]),
              "sudden flood": open_at(sudden["start"], sudden["end"]), "end": open_at(end - 1, end)}

    quiet = p95(first, creep["start"], TENANTS)
    shape, level = tuple(sudden["shape"]), sudden["clients"]
    flood = p95(sudden["start"], sudden["start"] + 240 * result["scale"], [CULPRITS["sudden-flood"]])
    f1 = {}
    for name, seen, load in (("quiet", quiet, {"rate": 2.0}), ("sudden flood", flood, {"concurrency": level})):
        found = f1_sim.predict(*(CHAT if name == "quiet" else shape), **load, kv_tokens=result["kv_tokens"])
        f1[name] = {"measured_p95_s": seen, "low_s": found.low_s, "high_s": found.high_s, "ok": found.low_s <= seen <= found.high_s}

    config, f2 = f2_v4.load_config(), {}
    for name, (prompt, output), load, seen in (("quiet", CHAT, 2.0, quiet), ("creeping overload", creep["shape"], creep["clients"], None),
                                               ("sudden flood", shape, level, flood)):
        said = f2_v4.judge(f2_v4.predict(prompt, output, load, config, result["kv_tokens"], random_arrivals=name == "quiet")["ttft"], TARGET_S)
        if seen is None:
            seen = p95(creep["start"] + CREEP_S * result["scale"], hang["start"], [CULPRITS["creeping-overload"]])
        f2[name] = {"said": said, "measured_p95_s": seen, "ok": said == ("PASS" if seen <= TARGET_S else "RISKY")}

    f3, f3_v5 = {}, {}
    for name, start, stop in (("creeping-overload", creep["start"], hang["start"]), ("sudden-flood", sudden["start"], sudden["end"])):
        for said, found in ((f3, explain([r for r in rows if start <= r.arrival < stop], targets, engine)),
                            (f3_v5, f3_loop.explain([r for r in rows if r.arrival < stop], targets, engine, start))):
            said[name] = {tenant: found["victims"][tenant]["answer"] for tenant in TENANTS if tenant in found["victims"]}
            said[name]["ok"] = all(said[name].get(tenant) == CULPRITS[name] for tenant in TENANTS)

    warned = warnings(kv)
    ticks = np.arange(creep["start"], hang["start"], 5.0)
    ordinary = [r for r in rows if r.tenant in TENANTS]
    slow = ticks[breach(ticks, np.array([r.arrival for r in ordinary]),
                        np.array([r.ttft if r.ttft is not None else np.nan for r in ordinary]), TARGET_S)]
    early = [t for t in warned if creep["start"] <= t < hang["start"]]
    f4 = {"false_alarms_while_quiet": sum(t < creep["start"] for t in warned), "warned_after_s": early[0] - creep["start"] if early else None,
          "slow_after_s": float(slow[0]) - creep["start"] if len(slow) else None}

    parts = {"service": all(share >= 0.99 for share in service.values()),
             "alerts": not alerts["quiet"] and not alerts["end"] and all(alerts[n] for n in ("overload", "hang", "crash", "sudden flood")),
             "F1": all(row["ok"] for row in f1.values()), "F2": all(row["ok"] for row in f2.values()), "F3": all(row["ok"] for row in f3.values()),
             "F4": not f4["false_alarms_while_quiet"] and bool(early) and bool(len(slow)) and early[0] < float(slow[0])}
    if attack is not None:
        parts["Gateway under attack"] = attack["verdict"] == "PASS"
    warm = result["lane"]["warm_up"]
    valid = result["scale"] == 1 and not result["rehearsal"] and warm["requests"] and warm["ok"] >= 0.99 * warm["requests"]
    return {"verdict": ("PASS" if all(parts.values()) else "FAIL") if valid else "NOT SCORED", "parts": parts, "service": service, "alerts": alerts,
            "F1": f1, "F2": f2, "F3": f3, "F3 v5": {"verdict": "PASS" if all(row["ok"] for row in f3_v5.values()) else "FAIL", **f3_v5}, "F4": f4}


def finite(value):
    """JSON has no NaN: a value that was never measured becomes null."""
    if isinstance(value, dict):
        return {key: finite(item) for key, item in value.items()}
    return None if isinstance(value, float) and not isfinite(value) else value


def score(out):
    result = json.loads((out / "result.json").read_text(encoding="utf-8"))
    folder = out / result["folder"]
    kv = [(row["t"], row["kv"]) for row in map(json.loads, (folder / "kv.jsonl").read_text(encoding="utf-8").splitlines())]
    attack = folder / "attack" / "result.json"
    return finite(judge(result, f3_loop.read_log(folder / "gateway.jsonl"), spans(folder / "notifications.jsonl"), kv,
                 json.loads(attack.read_text(encoding="utf-8")) if attack.is_file() else None))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--score", type=Path, metavar="DIR")
    parser.add_argument("--rehearse", action="store_true", help="use a stand-in for vLLM and the GPU")
    parser.add_argument("--scale", type=float, default=1.0)
    parser.add_argument("--resume", action="store_true", help="accepted from the runner; a stopped run starts from the beginning")
    parser.add_argument("--attack", action="store_true", help="run stress.gateway_worst against the same vLLM at the same time")
    for name in ("prometheus", "alertmanager"):
        parser.add_argument(f"--{name}", default=shutil.which(name) or shutil.which(name, path=str(Path.home() / "opt/bin")))
    args = parser.parse_args(argv)
    if args.score:
        found = score(args.score)
        (args.score / "score.json").write_text(json.dumps(found, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(found, indent=2))
        return 0 if found["verdict"] == "PASS" else 1
    if not args.out or not args.prometheus or not args.alertmanager:
        parser.error("--out, Prometheus and Alertmanager are required")
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=True)
    asyncio.run(measure(args))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
