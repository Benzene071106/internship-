"""What would a Gateway policy do to every team? Several teams share one simulated B200 server behind the real rules.

    python -m twinloop compare configs/scenarios/batch_flood.yaml

A policy is the two settings of gateway.yaml that decide who waits: `group_limits` (above the limit a request gets 429)
and `fair_queue`. The queue is the Gateway's own class. Latency ranges are made as in F2 v4: nearby loads, four arrival
sequences, and its widest margins. Those margins were calibrated on one team at a time, so a good answer here is only
ever "PASS (provisional)". A team can try again after a 429 and can have the Gateway's per-minute limits. Those come from
the Gateway's policy file, so they belong to the scenario and stay the same in every policy that is compared.
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field, replace
import heapq
from math import isnan
from multiprocessing import get_context
import os
from statistics import median
from typing import Iterable

from pydantic import BaseModel, ConfigDict, Field

from b200.loadtest import poisson_schedule
from enginesim import Engine, Request, Result, quantile, simulate
from gateway.fair_queue import make_queue, parse_fair_queue
from gateway.rates import Rates
from twinloop.f2_v4 import DURATION, MAX_RATE, NEARBY, SEEDS, UPPER_Q, Range, judge, load_config, supported

PASS = "PASS (provisional)"
ORDER = ("UNKNOWN", "RISKY", "BORDERLINE", PASS)  # from the worst
MAX_REPLAYS = 200  # a flood behind a fair queue took 130; far beyond that it is hopeless overload and minutes of work
Row = tuple[float, int, int, str]  # arrival, prompt tokens, output tokens, team


class Unsettled(Exception):
    """The fair queue could not be simulated in a reasonable time."""


class Team(BaseModel):
    """What one team sends, and what it was promised."""
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)
    prompt: int = Field(gt=0)
    output: int = Field(gt=0)
    rate_per_s: float = Field(ge=0.1)  # with fewer a run has too few requests for a p95
    ttft_p95_s: float | None = Field(None, gt=0)
    itl_p95_s: float | None = Field(None, gt=0)
    min_served: float = Field(0.0, ge=0, le=1)  # share of its requests that must get an answer in the end
    retries: int = Field(0, ge=0, le=100)  # how often its clients ask again after a 429; the wait counts from the first try
    retry_s: float = Field(1.0, ge=0.1, le=600)  # after how long, or as long as the Gateway's Retry-After says
    requests_per_minute: int | None = Field(None, gt=0)
    tokens_per_minute: int | None = Field(None, gt=0)


@dataclass(frozen=True)
class Policy:
    name: str = "today"
    group_limits: dict[str, int] = field(default_factory=dict)
    fair_queue: tuple | None = None  # (max_pending_tokens, weights[, slots])

    def __post_init__(self):
        if any(type(limit) is not int or limit < 0 for limit in self.group_limits.values()):
            raise ValueError("group_limits must map teams to whole numbers, 0 or more")
        if self.fair_queue is not None:
            parse_fair_queue(self.settings()["fair_queue"])

    @classmethod
    def from_settings(cls, name: str, settings: dict) -> "Policy":
        """`settings`: the two keys as they stand in gateway.yaml. Any other key is refused."""
        if not isinstance(settings, dict) or set(settings) - {"group_limits", "fair_queue"}:
            raise ValueError("a policy has only group_limits and fair_queue")
        limits = settings.get("group_limits") or {}
        if not isinstance(limits, dict) or not all(isinstance(team, str) for team in limits):
            raise ValueError("group_limits must map teams to whole numbers, 0 or more")
        return cls(name, limits, parse_fair_queue(settings.get("fair_queue")))

    def settings(self) -> dict:
        queue = self.fair_queue
        return {"group_limits": dict(self.group_limits),
                "fair_queue": None if queue is None else {"max_pending_tokens": queue[0], "weights": dict(queue[1]), **({"slots": queue[2]} if queue[2:] else {})}}


def meters(teams: dict[str, Team]) -> Rates:
    """The Gateway's own per-minute buckets, full at the start."""
    return Rates(*({name: limit for name, team in teams.items() if (limit := getattr(team, key))}
                   for key in ("tokens_per_minute", "requests_per_minute")), 0.0)


def limited(rows: list[Row], limits: dict[str, int], engine: Engine, teams: dict[str, Team]) -> list[tuple[Row, Result | None]]:
    """Limits only, in one run. Each free slot of a team takes the team's first attempt from then on that the meters let
    pass; the attempts passed over found every slot taken."""
    rates, lines, origin = meters(teams), {}, {}
    for i, row in enumerate(rows):
        lines.setdefault(row[3], []).append((row[0], i, 0))  # in order of time, so each one is a heap

    def enter(name: str, free: float) -> Request | None:
        line, team = lines[name], teams.get(name)
        while line:
            now, i, tries = heapq.heappop(line)
            _, prompt, output, _ = rows[i]
            wait = rates.admit(name, prompt + output, now) if now >= free else 0
            if now >= free and not wait:
                request = Request(now, prompt, output, name)
                origin[id(request)] = i, request  # kept, so that no other request gets the same id
                return request
            if team and tries < team.retries:
                heapq.heappush(line, (now + max(team.retry_s, wait), i, tries + 1))
        return None

    first = [request for name, line in lines.items() for _ in range(min(limits.get(name, len(line)), len(line)))
             if (request := enter(name, float("-inf")))]
    first.sort(key=lambda request: (request.arrival, origin[id(request)][0]))
    done = simulate(first, engine, on_finish=lambda r: enter(r.request.tenant, r.finish) if r.request.tenant in limits else None)
    served = {origin[id(r.request)][0]: r for r in done}
    return [(row, served.get(i)) for i, row in enumerate(rows)]


def dispatch(rows: Iterable[Row], policy: Policy, engine: Engine, teams: dict[str, Team] | None = None) -> list[tuple[Row, Result | None]]:
    """Every request with its result, or None if it was rejected. `teams`: who tries again, and who has a per-minute limit.

    With a fair queue a request is sent at an earlier one's first token, so the server is replayed until nothing moves.
    Time runs forward only: each replay settles at least the next event."""
    rows, teams = sorted(rows), teams or {}
    if policy.fair_queue is None:
        return limited(rows, policy.group_limits, engine, teams)
    sent = {i: row[0] for i, row in enumerate(rows)}
    slots = bool(policy.fair_queue[2:])
    for _ in range(MAX_REPLAYS):
        order = sorted(sent, key=lambda i: (sent[i], i))
        results = dict(zip(order, simulate([Request(sent[i], *rows[i][1:]) for i in order], engine)))
        queue, new, running = make_queue(*policy.fair_queue), {}, dict.fromkeys(policy.group_limits, 0)
        rates, tries = meters(teams), dict.fromkeys(range(len(rows)), 0)
        events = [(row[0], 2, i) for i, row in enumerate(rows)]  # at one moment: 0 finished, 1 first token, 2 arrives
        heapq.heapify(events)
        while events:
            now, kind, i = heapq.heappop(events)
            _, prompt, output, team = rows[i]
            if kind == 0:
                if team in running:
                    running[team] -= 1
                if not slots:
                    continue
                queue.finish(team)
            elif kind == 1:
                queue.done(prompt)
            else:
                full = team in running and running[team] >= policy.group_limits[team]
                wait = 0 if full else rates.admit(team, prompt + output, now)
                if full or wait:
                    if team in teams and tries[i] < teams[team].retries:
                        tries[i] += 1
                        heapq.heappush(events, (now + max(teams[team].retry_s, wait), 2, i))
                    continue
                if team in running:
                    running[team] += 1
                queue.add(team, prompt, output, i)
            for j in queue.ready():
                new[j] = now
                first, last = (results[j].first_token, results[j].finish) if j in results else (now, now)
                heapq.heappush(events, (max(now, first), 1, j))
                if slots or rows[j][3] in running:
                    heapq.heappush(events, (max(now, last), 0, j))
        if new == sent:
            return [(row, results.get(i)) for i, row in enumerate(rows)]
        sent = new
    raise Unsettled


def replays(jobs: list[tuple[list[Row], Policy, Engine, dict[str, Team]]]) -> list:
    """A fair queue takes seconds per replay, so it gets half of the processors. The rest is done here at once."""
    if not any(policy.fair_queue for _, policy, *_ in jobs):
        return [dispatch(*job) for job in jobs]
    with ProcessPoolExecutor(max(1, (os.cpu_count() or 2) // 2), mp_context=get_context("spawn")) as pool:
        return list(pool.map(dispatch, *zip(*jobs)))


def arrivals(teams: dict[str, Team], scale: float, seed: int) -> list[Row]:
    return [(offset, t.prompt, t.output, name) for i, (name, t) in enumerate(sorted(teams.items()))
            for offset, _ in poisson_schedule(t.rate_per_s * scale, DURATION, 1000 * i + seed)]


def outside(teams: dict[str, Team], settings: dict) -> str | None:
    """Why the model may not answer, or None."""
    if not teams:
        return "the scenario has no teams"
    for name, team in sorted(teams.items()):
        if reason := supported(team.prompt, team.output, team.rate_per_s, settings, True):
            return f"{name}: {reason}"
    if sum(team.rate_per_s for team in teams.values()) > MAX_RATE:
        return f"together the teams send more than the supported rate of {MAX_RATE:g} requests per second"
    return None


def share_verdict(share: Range, least: float) -> str:
    return PASS if share.lower >= least else "RISKY" if share.upper < least else "BORDERLINE"


def evaluate(teams: dict[str, Team], policy: Policy, engine: Engine | None = None, margins: dict | None = None) -> dict:
    """The verdict for one policy, with the ranges for every team that it rests on."""
    config = load_config()
    engine, margins = engine or Engine(), margins or config["margins"]["light"]
    head = {"policy": {"name": policy.name, **policy.settings()}, "gpu_tested": False}
    if reason := outside(teams, config["engine"]):
        return {**head, "verdict": "UNKNOWN", "reason": reason, "teams": {}}
    ends = {name: {"ttft": [], "itl": [], "served": []} for name in teams}
    middle = {name: {"ttft": [], "itl": [], "served": []} for name in teams}
    runs = [(scale, seed) for scale in NEARBY for seed in SEEDS]
    try:
        done = replays([(arrivals(teams, *run), policy, engine, teams) for run in runs])
    except Unsettled:
        return {**head, "verdict": "UNKNOWN", "reason": "the overload is too large to simulate a fair queue", "teams": {}}
    for (scale, _), rows in zip(runs, done):
        for name in teams:
            requests = [(row[0], result) for row, result in rows if row[3] == name]
            served = [(start, r) for start, r in requests if r]
            values = {"ttft": [r.first_token - start for start, r in served],
                      "itl": [r.itl for _, r in served if not isnan(r.itl)]}
            found = {metric: [quantile(v, 0.95), quantile(v, UPPER_Q)] for metric, v in values.items() if v}
            if requests:
                found["served"] = [len(served) / len(requests)]
            for metric, numbers in found.items():
                ends[name][metric] += numbers
                if scale == 1.0:
                    middle[name][metric].append(numbers[0])
    report, problems = {}, {}
    for name, team in sorted(teams.items()):
        checks = {}
        for metric, target in (("ttft", team.ttft_p95_s), ("itl", team.itl_p95_s)):
            low, high = margins[metric]
            if ends[name][metric]:
                span = Range(min(ends[name][metric]) * low, median(middle[name][metric] or ends[name][metric]),
                             max(ends[name][metric]) * high)
                verdict = None if target is None else judge(span, target).replace("PASS", PASS)
                checks[metric] = {**vars(span), "target_s": target, "verdict": verdict}
            else:
                checks[metric] = {"lower": None, "point": None, "upper": None, "target_s": target,
                                  "verdict": None if target is None else "RISKY"}
        shares = ends[name]["served"] or [0.0]
        share = Range(min(shares), median(middle[name]["served"] or shares), max(shares))
        checks["served"] = {**vars(share), "target": team.min_served, "verdict": share_verdict(share, team.min_served)}
        report[name] = checks
        for metric, words in (("ttft", "first token"), ("itl", "time between tokens"), ("served", "served share")):
            if checks[metric]["verdict"] in ("RISKY", "BORDERLINE"):
                problems.setdefault(checks[metric]["verdict"], []).append(f"{name}'s {words}")
    if "RISKY" in problems:
        verdict, reason = "RISKY", f"misses the promise: {', '.join(problems['RISKY'])}"
    elif problems:
        verdict, reason = "BORDERLINE", f"too close to call: {', '.join(problems['BORDERLINE'])}"
    else:
        verdict, reason = PASS, "every promise holds in the simulation; no GPU test covers a mix of teams yet"
    return {**head, "verdict": verdict, "reason": reason, "teams": report}


def strain(report: dict) -> float:
    """How close the worst team comes to its latency target: 1 is exactly on it."""
    ratios = [check["upper"] / check["target_s"] for team in report["teams"].values()
              for check in (team["ttft"], team["itl"]) if check["target_s"] and check["upper"] is not None]
    return max(ratios, default=0.0)


def compare(teams: dict[str, Team], policies: Iterable[Policy], engine: Engine | None = None,
            margins: dict | None = None) -> dict:
    """All policies on the same arrivals, best first. `best` is None when none keeps every promise."""
    reports = [evaluate(teams, policy, engine, margins) for policy in policies]
    reports.sort(key=lambda r: (-ORDER.index(r["verdict"]), strain(r)))
    best = reports[0]["policy"]["name"] if reports and reports[0]["verdict"] == PASS else None
    return {"kind": "MODELED", "best": best, "scenario": {name: team.model_dump() for name, team in sorted(teams.items())},
            "policies": reports}
