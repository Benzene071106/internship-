"""The whole chain at once on real vLLM: a team floods, F3 names it, the twin proposes a limit, F2 judges it, the limit is
approved, applied and rolled back. Plan and pass marks: docs/evidence/whole_chain_prereg.md.

    python -m stress.whole_chain --base URL --model NAME --pid PID --vllm-log FILE --out DIR [--resume]   # quiet GPU, ~100 minutes
    python -m stress.whole_chain --rehearse --only 1 --out /tmp/chain    # a stand-in with the simulator's speed; judges nothing
    python -m stress.whole_chain --score DIR                             # once, after the run

NOBODY APPROVES ANYTHING HERE. The two people who propose and approve are scripted test identities with keys that exist only
for one episode, and the Gateway, its settings and the history are copies in DIR. No real Gateway is touched.
F3 (v5, not yet the version in use), the twin, the Console, the approval, `apply` and `rollback` are the product's own. Two steps are the test's, because the
product leaves them to a person: when to ask F3, and which limits to try.
"""
import argparse
import asyncio
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
import json
from math import inf
from multiprocessing import get_context
import os
from pathlib import Path
import random
from secrets import token_urlsafe
import signal
from statistics import median
import subprocess
import sys
from time import time

import aiohttp
import yaml

from b200.loadtest import GAUGE, fetch_metrics, parse_kv_cache_tokens, poisson_schedule, scalar
from b200.night_queue import MODEL
from enginesim import quantile
from gateway.app import load_config
from scripts.drills import until
from scripts.f3_second import gpu
from stress.fair_queue_gpu import alive, gateway, raise_file_limit, ready
from stress.gateway_stress import ROOT
from stress.scorecard_gpu import Program, descendants
from twinloop.f3_loop import read_log
from twinloop.policy_sim import PASS

PLAN = ROOT / "docs/evidence/whole_chain_plan.json"  # The episodes and the predictions, from scripts/whole_chain_check.py.
LIVE_PLAN = PLAN.with_name("whole_chain_live_plan.json")
TARGET_S = 5.0               # The promise to every team: 95% of first tokens within this time.
LIMITS = (128, 64, 32, 16)   # What the test asks the twin about, loosest first.
CALM_S, WATCH_S = 45, 330    # Before the flood, and how long the chain has to act after it began.
LOOK_S, RECENT_S, LOG_S = 10, 60, 180  # Look this often, for slow answers of the last RECENT_S. F3 gets the last LOG_S of the log.
SETTLE_S, HOLD_S, BACK_S = 15, 120, 150  # After a restart: let it settle, measure with the limit, measure after the rollback.
LIVE_SETTLE_S, LIVE_S, LIVE_LOST = 60, 15, 0.01  # --live: the flood's begun answers finish first; a limit is in use this soon; so few others are cut off.
STALL_AT_S, STALL_S = 60, 40
PROPOSER, APPROVER, OPERATOR = "TEST-scripted-proposer", "TEST-scripted-approver", "TEST-scripted-operator"
WHY = "TEST identity in an unattended test. No person has looked at this."
MARKS = ("right team named", "limit applied", "F2 judged both loads right", "others recovered", "slow again after the rollback", "settings restored")
LIVE_MARKS = ("in use at once", "nobody cut off")
LIVE_NEEDED = 6              # The prediction itself gives one of these 8 floods no limit, because F2 calls the load behind it BORDERLINE.
NEEDED = 7                   # Of the 8 floods. Both episodes without a culprit must be left alone, always.


def p95(values):
    return quantile(values, 0.95) if values else None


def answered(log):
    """The answered requests, or none if the log does not exist yet or its last line is still being written: look again later."""
    try:
        return read_log(log)
    except (OSError, ValueError):
        return []


def slow(rows, now):
    """Teams whose answers of the last minute broke the promise. rows: what the Gateway's log says (twinloop.f3_loop.Timed)."""
    recent = {}
    for r in rows:
        if r.finish and now - RECENT_S <= r.finish <= now and r.ttft is not None:
            recent.setdefault(r.tenant, []).append(r.ttft)
    return {team for team, seen in recent.items() if len(seen) >= 10 and p95(seen) > TARGET_S}


def f3(rows, teams, now, kv_tokens):
    """{version: {team: answer}}. v5 decides, because v4 is wrong about floods that still run: it misses the requests that wait."""
    from enginesim import Engine
    from twinloop import f3_incident, f3_loop

    targets, engine = dict.fromkeys(teams, TARGET_S), Engine(kv_tokens=kv_tokens)
    found = {"v5": f3_loop.explain(rows, targets, engine, now - LOG_S), "v4": f3_incident.explain([r for r in rows if r.arrival >= now - LOG_S], targets, engine)}
    return {version: {team: victim["answer"] for team, victim in said["victims"].items()} for version, said in found.items()}


def blamed(answers):
    """The one team that F3 names for others, or None if it names nobody or two."""
    names = {answer for team, answer in answers.items() if answer in answers and answer != team}
    return names.pop() if len(names) == 1 else None


def measured_teams(rows, now):
    """Each team's load for the twin, or None if the log cannot say yet. Requests that still wait are not in the log, so only the
    time before the oldest of them counts."""
    ends = [r.finish - r.arrival for r in rows if r.finish and now - RECENT_S <= r.finish <= now]
    cut, teams = now - max(ends, default=inf), {}
    for team in {r.tenant for r in rows}:
        own = [r for r in rows if r.tenant == team and r.arrival <= cut]
        if len(own) < 10 or cut - min(r.arrival for r in own) < 5:
            return None
        teams[team] = {"prompt": round(median(r.prompt for r in own)), "output": round(median(r.output for r in own)),
                       "rate_per_s": round((len(own) - 1) / (max(r.arrival for r in own) - min(r.arrival for r in own)), 2), "ttft_p95_s": TARGET_S}
    return teams


def scenario(teams, culprit):
    """What the Console is asked. The culprit gets no promise: the question is what protects the others."""
    teams = {name: {**team, "ttft_p95_s": None if name == culprit else TARGET_S} for name, team in teams.items()}
    return {"teams": teams, "policies": {f"limit {n}": {"group_limits": {culprit: n}} for n in LIMITS}}


def let_in(report, teams, culprit):
    """The culprit's load behind a limit, in the only form that F2 may call safe: one team, at random, per second."""
    return round(float(teams[culprit]["rate_per_s"] * report["teams"][culprit]["served"]["point"]), 2)


def f2(team, rate, folder):
    """F2 v4 as it is, with the test's own targets: configs/slos.yaml has no team with only a first-token promise."""
    from twinloop import f2_v4
    from twinloop.audit import SQLiteAuditStore
    from twinloop.mechanism import Mechanism

    serving = json.loads((ROOT / "configs/serving_b200.json").read_text(encoding="utf-8"))
    slos = Path(folder) / "slos.yaml"
    slos.write_text(yaml.safe_dump({"window_s": 10, "targets": {"team": {"ttft_p95_s": TARGET_S}}}), encoding="utf-8")
    found = f2_v4.evaluate({"shape": [team["prompt"], team["output"]], "rate_per_s": float(rate), "group": "team", "serving": serving},
                           mechanism=Mechanism.from_config(serving), slo_path=slos, gate_path=ROOT / "configs/f1_gate_state.json",
                           audit=SQLiteAuditStore(Path(folder) / "f2.sqlite"))
    return {"verdict": found["verdict"], "reason": found["reason"], "rate_per_s": rate}


def pick(reports, teams, culprit, folder):
    """The loosest limit that the twin and F2 both accept. Returns its name or None, and what F2 said."""
    judged = {"flood": f2(teams[culprit], teams[culprit]["rate_per_s"], folder)}
    for name in (f"limit {limit}" for limit in LIMITS):
        if reports[name]["verdict"] == PASS:
            judged[name] = f2(teams[culprit], let_in(reports[name], teams, culprit), folder)
            if judged[name]["verdict"] == "PASS":
                return name, judged
    return None, judged


async def command(*args):
    """One command of the product. Returns its exit code and output."""
    child = await asyncio.create_subprocess_exec(sys.executable, "-m", *map(str, args), cwd=ROOT,
                                                 stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        text = (await child.communicate())[0].decode()
    finally:
        if child.returncode is None:
            child.kill()
    return child.returncode, text


class Episode:
    def __init__(self, plan, folder, args, base, pid, kv_tokens, client, pool):
        self.plan, self.folder, self.args, self.base, self.pid, self.kv_tokens = plan, folder, args, base, pid, kv_tokens
        self.client, self.pool = client, pool
        self.rows, self.tasks, self.out = [], set(), {"name": plan["name"], "kind": plan["kind"], "start": time(), "looks": []}
        self.gateway = gateway(folder, "gateway", base, auth="off")
        self.yaml = folder / "gateway.yaml"
        self.original = self.yaml.read_bytes()
        self.keys = {name: token_urlsafe(32) for name in (PROPOSER, APPROVER)}
        lines = [f"{role} - {sha256(self.keys[name].encode()).hexdigest()} name={name}" for role, name in (("operator", PROPOSER), ("admin", APPROVER))]
        (folder / "console-keys").write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.console = Program("console", folder, lambda _: (sys.executable, "-m", "console.server"), {
            "OPS_CONSOLE_KEYS_FILE": str(folder / "console-keys"), "CONSOLE_AUDIT": str(folder / "history.sqlite"),
            "CONSOLE_GATEWAY_CONFIG": str(self.yaml), "OPS_AUDIT_LOG": str(folder / "console-audit.jsonl")})
        self.console.env["CONSOLE_PORT"] = str(self.console.port)

    async def send(self, team, prompt, output):
        """One request, as its client sees it. A row that has no TTFT when the episode ends still waits then."""
        row = {"team": team, "start": time(), "status": None, "ttft_s": None, "end": None}
        self.rows.append(row)
        body = {"model": self.args.model, "prompt": [random.randrange(1000, 30000) for _ in range(prompt)], "max_tokens": output,
                "min_tokens": output, "ignore_eos": True, "temperature": 0, "stream": True}
        try:
            async with self.client.post(f"http://{self.gateway.address}/v1/completions", headers={"X-Group": team}, json=body) as reply:
                async for _ in reply.content.iter_any():
                    if reply.status == 200 and row["ttft_s"] is None:
                        row["ttft_s"] = time() - row["start"]
                row["status"] = reply.status
        except aiohttp.ClientError:
            row["status"] = 0  # Refused or cut off: the Gateway was restarting.
        row["end"] = time()

    async def traffic(self, team, load, seed, begin, seconds=1500):
        prompt, output, rate = load
        for offset, _ in poisson_schedule(rate, seconds, seed):
            await asyncio.sleep(max(0, begin + offset - time()))
            task = asyncio.create_task(self.send(team, prompt, output))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)

    def note(self, event, **more):
        self.out[event] = {"at": time(), **more}
        print(f"{self.plan['name']}: {event} {json.dumps(more)[:300]}", flush=True)

    async def look(self):
        """One look at the log. F3 is asked only when a team is slow."""
        now = time()
        rows = answered(self.folder / "gateway.jsonl")
        teams = slow(rows, now)
        if not teams:
            return None, None
        said = await asyncio.get_running_loop().run_in_executor(self.pool, f3, rows, list(self.plan["loads"]), now, self.kv_tokens)
        name = blamed(said["v5"])
        self.out["looks"].append({"at": now, "took_s": round(time() - now, 1), "slow": sorted(teams), "answers": said, "blamed": name})
        return name, measured_teams([r for r in rows if r.arrival >= now - LOG_S], now)

    async def ask(self, who, method, path, **options):
        async with self.client.request(method, f"http://{self.console.address}{path}", headers={"Authorization": f"Bearer {self.keys[who]}"},
                                       **options) as reply:
            text = await reply.text()
            if reply.status != 200:
                raise RuntimeError(f"the Console said {reply.status}: {text[:300]}")
            return json.loads(text)

    async def decide(self, culprit, teams):
        """The twin compares the limits, F2 judges, and the loosest limit that both accept is proposed and approved."""
        asked = scenario(teams, culprit)
        found = await self.ask(PROPOSER, "GET", "/api/studio/compare", params={"scenario": json.dumps(asked)})
        reports = {r["policy"]["name"]: r for r in found["policies"]}
        chosen, judged = await asyncio.get_running_loop().run_in_executor(self.pool, pick, reports, teams, culprit, str(self.folder))
        self.note("twin", teams=teams, verdicts={name: r["verdict"] for name, r in reports.items()}, f2=judged, chosen=chosen,
                  predicted=reports[chosen]["teams"] if chosen else None)
        if not chosen:
            return None
        number = (await self.ask(PROPOSER, "POST", "/api/studio/propose", json={**asked, "policy": chosen}))["change"]
        await self.ask(APPROVER, "POST", "/api/studio/decide", json={"change": number, "approve": True, "reason": WHY})
        return number

    async def change(self, action, number):
        """The command that a person would type on the Gateway's host, and the restart it asks for."""
        code, text = await command("twinloop", "--audit", self.folder / "history.sqlite", "change", action, number, "--gateway", self.yaml,
                                   "--by", OPERATOR, "--reason", WHY)
        if code:
            raise RuntimeError(text[-300:])
        down = time()
        if self.args.live:  # The running Gateway follows group_limits by itself.
            await until(self.in_use)
        else:
            await self.gateway.stop()  # As systemd or Docker would: it finishes what it can, for up to two minutes.
            await self.gateway.start()
            await ready(self.client, self.gateway)
        self.note(action, down_s=round(time() - down, 1), settings=yaml.safe_load(self.yaml.read_text(encoding="utf-8")).get("group_limits"))

    async def run(self):
        """Raises only if the test itself breaks. A chain that stops half-way is a result."""
        await self.gateway.start()
        await self.console.start()
        await ready(self.client, self.gateway)
        await until(self.console_answers)
        begin, traffic = time(), []
        self.out.update(begin=begin, live=self.args.live)
        for index, (team, load) in enumerate(self.plan["loads"].items()):
            wait = CALM_S if self.plan["kind"] != "stall" and team == self.plan["loud"] else 0
            traffic.append(asyncio.create_task(self.traffic(team, load, self.plan["seed"] + index, begin + wait)))
        stall = asyncio.create_task(self.stall()) if self.plan["kind"] == "stall" else None
        try:
            await asyncio.sleep(CALM_S)
            await self.chain(begin + CALM_S + WATCH_S)
        except (RuntimeError, KeyError, ValueError) as error:
            self.note("broke", error=f"{type(error).__name__}: {error}")
        finally:
            for task in (*traffic, *filter(None, [stall])):
                task.cancel()
            await asyncio.gather(*traffic, *filter(None, [stall]), return_exceptions=True)
            self.out["end"] = time()
            for task in list(self.tasks):
                task.cancel()
            await asyncio.gather(*self.tasks, return_exceptions=True)
            await self.gateway.stop(kill=True)
            await self.console.stop()
        self.out["restored"] = self.yaml.read_bytes() == self.original
        code, text = await command("twinloop", "--audit", self.folder / "history.sqlite", "history", "--subject", "policy-change")
        self.out["history"] = [json.loads(line)["payload"] for line in text.splitlines()] if code == 0 else []
        for step in self.out["history"]:
            step.pop("report", None)
        return {**self.out, "requests": self.rows}

    async def in_use(self):
        async with self.client.get(f"http://{self.gateway.address}/metrics") as reply:
            return f'gateway_config_info{{digest="{load_config(self.yaml).digest}"}} 1.0' in await reply.text()

    async def console_answers(self):
        try:
            async with self.client.get(f"http://{self.console.address}/healthz") as reply:
                return reply.status == 200
        except aiohttp.ClientError:
            return False

    async def stall(self):
        """The engine stops for a while. That is nobody's fault, and no limit would help."""
        await asyncio.sleep(STALL_AT_S)
        paused = descendants(self.pid) or [self.pid]
        try:
            for pid in paused:
                os.kill(pid, signal.SIGSTOP)
            await asyncio.sleep(STALL_S)
        finally:
            for pid in paused:
                os.kill(pid, signal.SIGCONT)

    async def chain(self, deadline):
        last = None
        while time() < deadline:
            name, teams = await self.look()
            if name and name == last and teams:  # F3 has to say it twice in a row.
                break
            last = name
            await asyncio.sleep(LOOK_S)
        else:
            return
        self.note("named", team=name)
        number = await self.decide(name, teams)
        if number is None:
            return
        await self.change("apply", number)
        await asyncio.sleep((LIVE_SETTLE_S if self.args.live else SETTLE_S) + HOLD_S)
        await self.change("rollback", number)
        await asyncio.sleep(BACK_S)


def waits(episode, teams, start, stop):
    """TTFT p95 per team of the requests sent in a period. Who still waited at the end had waited at least that long."""
    found = {}
    for team in teams:
        own = [r for r in episode["requests"] if r["team"] == team and start <= r["start"] < stop]
        seen = [r["ttft_s"] if r["ttft_s"] is not None else episode["end"] - r["start"] if r["end"] is None else inf for r in own if r["status"] != 429]
        found[team] = p95(seen) if len(seen) >= 20 else None
    return found


def judge_episode(plan, episode):
    """Every mark of one episode, and what else is worth telling."""
    v4 = [blamed(look["answers"]["v4"]) for look in episode["looks"]]
    v4 = next((name for name, again in zip(v4, v4[1:]) if name and name == again), None)
    named, applied, back = (episode.get(key) for key in ("named", "apply", "rollback"))
    steps = [(step["action"], step["by"]) for step in episode["history"]]
    if plan["kind"] != "flood":
        return {"passed": not steps and named is None, "changes": len(steps), "named": named and named["team"], "v4 named": v4,
                "answers": [look["answers"] for look in episode["looks"]], "broke": episode.get("broke")}
    loud, others = plan["loud"], [team for team in plan["loads"] if team != plan["loud"]]
    start = episode["begin"] + CALM_S
    live = episode.get("live", False)
    settled = applied["at"] + (LIVE_SETTLE_S if live else SETTLE_S) if applied else None
    limited = waits(episode, others, settled, settled + HOLD_S) if applied else {}
    after = waits(episode, others, back["at"], back["at"] + BACK_S) if back else {}
    twin = episode.get("twin") or {}
    chosen, verdicts = twin.get("chosen"), twin.get("f2", {})
    marks = dict(zip(MARKS, (
        named is not None and named["team"] == loud,
        bool(applied) and [action for action, _ in steps] == ["PROPOSED", "APPROVED", "APPLIED", "ROLLED_BACK"] and steps[0][1] != steps[1][1],
        verdicts.get("flood", {}).get("verdict") == "RISKY" and bool(chosen) and verdicts[chosen]["verdict"] == "PASS",
        bool(limited) and all(value is not None and value <= TARGET_S for value in limited.values()),
        bool(after) and any(value is not None and value > TARGET_S for value in after.values()),
        bool(episode["restored"]))))
    if live:
        changes = [step for step in (applied, back) if step]
        near = [r["status"] in (0, 502) for r in episode["requests"] if r["team"] in others
                and any(step["at"] - step["down_s"] <= r["start"] < step["at"] + LIVE_SETTLE_S for step in changes)]
        marks.update(zip(LIVE_MARKS, (len(changes) == 2 and all(step["down_s"] <= LIVE_S for step in changes), bool(near) and sum(near) <= LIVE_LOST * len(near))))
    sent = [r for r in episode["requests"] if r["team"] == loud and applied and settled <= r["start"] < settled + HOLD_S]
    served = sum(r["status"] != 429 for r in sent) / len(sent) if sent else None
    predicted = twin.get("predicted") or {}
    return {"passed": all(marks.values()), "marks": marks, "named": named and named["team"], "v4 named by then": v4, "wrong team limited": bool(applied) and named["team"] != loud,
            "chosen": chosen, "seconds": {"flood to named": named and named["at"] - start, "flood to limit": applied and applied["at"] - start},
            "ttft_p95_s": {"calm": waits(episode, others, episode["begin"], start), "limited": limited, "after rollback": after},
            "twin": {team: {"lower": predicted[team]["ttft"]["lower"], "upper": predicted[team]["ttft"]["upper"], "measured": limited.get(team)} for team in others if team in predicted},
            "served": {"measured": served, "predicted": predicted.get(loud, {}).get("served", {}).get("point")},
            "restart_s": [step["down_s"] for step in (applied, back) if step],
            "lost while restarting": sum(r["team"] in others and r["status"] in (0, 502) for r in episode["requests"]), "broke": episode.get("broke")}


def judge(plan, episodes):
    """episodes: {name: what `Episode.run` returned}."""
    found = {p["name"]: judge_episode(p, episodes[p["name"]]) for p in plan}
    floods, quiet = ([p["name"] for p in plan if (p["kind"] == "flood") == flood] for flood in (True, False))
    passed = sum(found[name]["passed"] for name in floods)
    wrong = [name for name in floods if found[name]["wrong team limited"]]
    touched = [name for name in quiet if not found[name]["passed"]]
    ranges = [row["lower"] <= row["measured"] <= row["upper"] for name in floods for row in found[name]["twin"].values() if row["measured"] is not None]
    return {"verdict": "PASS" if passed >= (LIVE_NEEDED if any(row.get("live") for row in episodes.values()) else NEEDED) and not wrong and not touched else "FAIL",
            "approval": WHY, "floods passed": f"{passed} of {len(floods)}", "wrong team limited": wrong, "changed without a culprit": touched,
            "by step": {mark: sum(found[name]["marks"][mark] for name in floods) for mark in found[floods[0]]["marks"]},
            "only reported: floods where F3 v4 had named the right team by then": sum(found[name]["v4 named by then"] == p["loud"] for p in plan for name in [p["name"]] if name in floods),
            "only reported: measured inside the twin's range": f"{sum(ranges)} of {len(ranges)}", "episodes": found}


def load_plan(live=False):
    return json.loads((LIVE_PLAN if live else PLAN).read_text(encoding="utf-8"))["episodes"]


def saved(path):
    """The episodes that are done. A last line that was cut off by a kill is removed."""
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8")
    if text and not text.endswith("\n"):
        path.write_text(text := text[:text.rfind("\n") + 1], encoding="utf-8")
    return {row["name"]: row for row in map(json.loads, text.splitlines())}


async def idle(client, base, watch):
    """Our server has nothing left to do. Then any use of the GPU is somebody else's."""
    async def nothing():
        metrics = await fetch_metrics(client, base)
        return metrics is not None and not scalar(metrics, GAUGE["running"]) and not scalar(metrics, GAUGE["waiting"])
    await until(nothing, 300)
    for _ in range(3 if watch else 0):
        await asyncio.sleep(1.5)
        if (await gpu())[1] < 5:
            return True
    return not watch


async def measure(args):
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    raise_file_limit()
    args.out.mkdir(parents=True, exist_ok=True)
    path, plan, stand_in = args.out / "episodes.jsonl", load_plan(args.live), None
    done = saved(path)
    if args.rehearse:
        stand_in = Program("vllm", args.out, lambda port: (sys.executable, "-m", "stress.sim_vllm", port), {})
        await stand_in.start()
    base, pid = (f"http://{stand_in.address}", stand_in.child.pid) if stand_in else (args.base.rstrip("/"), args.pid)
    kv_tokens = 477_504 if stand_in else parse_kv_cache_tokens(args.vllm_log)
    if not kv_tokens:
        raise SystemExit("vLLM did not report its KV cache size")
    try:
        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=0), timeout=aiohttp.ClientTimeout(total=1500)) as client:
            with ProcessPoolExecutor(1, mp_context=get_context("spawn")) as pool:
                await until(lambda: fetch_metrics(client, base))
                for number, episode in enumerate(plan, 1):
                    if episode["name"] in done or args.only and number not in args.only:
                        continue
                    if not await idle(client, base, not stand_in):
                        raise SystemExit("PAUSED: someone else is using the GPU. Nothing is lost; start again later.")
                    folder = args.out / f"{number:02}-{time():.0f}"
                    folder.mkdir()
                    row = await Episode(episode, folder, args, base, pid, kv_tokens, client, pool).run()
                    if not alive(pid):
                        raise SystemExit("vLLM has stopped, so the measurement is not complete")
                    if not await idle(client, base, not stand_in):  # Decided before the result is looked at.
                        raise SystemExit("PAUSED: someone else was using the GPU. That episode is dropped, the others are kept.")
                    with path.open("a", encoding="utf-8") as file:
                        file.write(json.dumps({**row, "kv_tokens": kv_tokens, "folder": folder.name}) + "\n")
                    print(f"episode {number} of {len(plan)} done: {episode['name']}", flush=True)
    finally:
        if stand_in:
            await stand_in.stop(kill=True)
    done = saved(path)
    if args.rehearse:
        for episode in plan:
            if episode["name"] in done:
                print(json.dumps(judge_episode(episode, done[episode["name"]]), indent=1))
        return
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    (args.out / "result.json").write_text(json.dumps({"verdict": "MEASURED", "commit": commit, "episodes": len(done), "approval": WHY}) + "\n", encoding="utf-8")


def finite(value):
    """JSON has no infinity: a request that never got an answer."""
    if isinstance(value, dict):
        return {key: finite(item) for key, item in value.items()}
    return "never" if value == inf else value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--resume", action="store_true", help="accepted from the runner; finished episodes are always kept")
    parser.add_argument("--base", help="address of the vLLM to use")
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--pid", type=int, help="process of that vLLM; one episode pauses it for 40 seconds")
    parser.add_argument("--vllm-log", type=Path)
    parser.add_argument("--rehearse", action="store_true", help="start a stand-in for vLLM; judges nothing")
    parser.add_argument("--live", action="store_true", help="the Gateway follows a limit without a restart; other episodes and marks. Also needed with --score")
    parser.add_argument("--only", type=int, nargs="+", help="with --rehearse: these episodes")
    parser.add_argument("--score", type=Path, metavar="DIR")
    args = parser.parse_args(argv)
    if args.score:
        json.loads((args.score / "result.json").read_text(encoding="utf-8"))  # Only a complete measurement is scored.
        found = finite(judge(load_plan(args.live), saved(args.score / "episodes.jsonl")))
        with (args.score / "score.json").open("x", encoding="utf-8") as file:
            json.dump(found, file, indent=1)
        print(json.dumps(found, indent=1))
        return 0 if found["verdict"] == "PASS" else 1
    if not args.out or args.rehearse == bool(args.base and args.pid and args.vllm_log) or args.only and not args.rehearse:
        parser.error("give --out, and either --base, --pid and --vllm-log, or --rehearse")
    args.out = args.out.resolve()
    os.chdir(ROOT)
    asyncio.run(measure(args))
    return 0


if __name__ == "__main__":
    sys.exit(main())
