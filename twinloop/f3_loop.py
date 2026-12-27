"""F3 v5, a candidate next to v4: also right about long incidents (docs/evidence/f3_v5_prereg.md).

v4 replays every request at the time in the log, on a server that starts empty. Two things go wrong in a long incident:
- Clients that wait for an answer before they ask again are held back by a full server. Take another team away, and they
  would ask more. v5 finds such teams in the log and lets them ask again in the replay, as soon as an answer is there.
- A look at the last minutes misses the queue that was there before. v5 starts its replay earlier than it judges.
Without such clients and without earlier requests, v5 gives exactly v4's answer.
"""
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, replace
import json
from pathlib import Path
from random import Random
from statistics import fmean, median

from enginesim import Engine, Request, quantile, simulate
from twinloop.f3_blame import interference
from twinloop.f3_incident import AGREE, CONSTANTS, DRAWS, JITTER_S, MAX_TENANTS, NON_LOAD_FACTOR, NON_LOAD_S, SPEED, Logged, decide

MIN_ANSWERS = 20      # a team needs this many requests after its first answer before it can count as waiting clients
FOLLOWS = 1 / 3       # its requests must come this much sooner after an answer than the same requests shifted in time
SHIFTS_S = (0.37, 0.71, 1.13)
LEAD_S = 600.0        # how far back the replay may start


@dataclass(frozen=True)
class Timed(Logged):
    finish: float | None = None


def waits_for_answers(rows: list[Timed]) -> bool:
    """Do this team's requests follow its own answers? Then its clients ask again when they have been answered."""
    ends = sorted(r.finish for r in rows if r.finish is not None)
    if not ends:
        return False

    def gap(shift):
        times = [r.arrival + shift for r in rows]
        gaps = [t - ends[bisect_right(ends, t) - 1] for t in times if ends[0] <= t <= ends[-1] + shift]
        return median(gaps) if len(gaps) >= MIN_ANSWERS else None
    seen, shifted = gap(0.0), [g for s in SHIFTS_S if (g := gap(s)) is not None]
    return seen is not None and bool(shifted) and seen < FOLLOWS * min(shifted)


def chains(rows: list[Timed]) -> list[list[tuple[Timed, float]]]:
    """One list per client: its requests, each with the pause since the answer before it."""
    out, free = [], []  # free: (finish, chain) of answered clients
    pending = sorted(rows, key=lambda r: r.arrival)
    busy = []
    for row in pending:
        free += [c for c in busy if c[-1][0].finish is not None and c[-1][0].finish <= row.arrival]
        busy = [c for c in busy if c[-1][0].finish is None or c[-1][0].finish > row.arrival]
        if free:
            chain = max(free, key=lambda c: c[-1][0].finish)
            free.remove(chain)
            chain.append((row, row.arrival - chain[-1][0].finish))
        else:
            out.append(chain := [(row, 0.0)])
        busy.append(chain)
    return out


def split(rows, engine, targets, seed, start, end, waiting):
    """As in v4, one replay per subset, but teams in `waiting` ask again when they are answered."""
    random = Random(seed)
    shift = {id(r): random.uniform(0, JITTER_S) for r in rows}
    tenants = sorted({r.tenant for r in rows})
    clients = {t: chains([r for r in rows if r.tenant == t]) for t in waiting}

    def ttft(subset):
        requests, follow = [], {}
        for r in rows:
            if r.tenant in subset and r.tenant not in waiting:
                requests.append(Request(r.arrival + shift[id(r)], r.prompt, r.output, r.tenant))
        for tenant in waiting & subset:
            for chain in clients[tenant]:
                row = chain[0][0]
                request = Request(row.arrival + shift[id(row)], row.prompt, row.output, tenant)
                requests.append(request)
                follow[id(request)] = (request, chain, 0)  # keeps the request alive, so that its id stays its own

        def ask_again(result):
            if id(result.request) not in follow:
                return None
            _, chain, at = follow.pop(id(result.request))
            row, pause = chain[at + 1] if at + 1 < len(chain) else (chain[at][0], median(p for _, p in chain))
            if result.finish + pause > end:
                return None
            request = Request(result.finish + pause, row.prompt, row.output, tenant=row.tenant)
            follow[id(request)] = (request, chain, min(at + 1, len(chain) - 1))
            return request
        results = simulate(requests, engine, on_finish=ask_again if follow else None)
        out = {}
        for t in subset:
            values = [r.ttft for r in results if r.request.tenant == t and r.request.arrival >= start]
            out[t] = quantile(values, 0.95) if values else 0.0
        return out

    if len(tenants) == 1:
        return {tenants[0]: ttft(frozenset(tenants))}
    matrix = interference(tenants, ttft, targets)
    return {v: {v: matrix["solo_ttft_p95_s"][v], **matrix["rise_s"][v]} for v in tenants}


def explain(rows: Iterable[Timed], targets: dict[str, float], engine: Engine = Engine(), start: float = float("-inf"),
            draws: int = DRAWS) -> dict:
    """v4's answers about the requests from `start` on. Earlier rows only say what the server was doing by then."""
    rows = sorted((r for r in rows if r.arrival >= start - LEAD_S), key=lambda r: r.arrival)
    judged = [r for r in rows if r.arrival >= start]
    tenants = {r.tenant for r in rows}
    if not judged or len(tenants) > MAX_TENANTS:
        raise ValueError(f"F3 needs requests from 1 to {MAX_TENANTS} tenants")
    if any(not 0 < targets.get(t, 0.0) < float("inf") for t in tenants):
        raise ValueError("Every tenant needs a positive TTFT target")
    by_tenant = defaultdict(list)
    for r in rows:
        by_tenant[r.tenant].append(r)
    waiting = frozenset(t for t, own in by_tenant.items() if waits_for_answers(own))
    end, runs = rows[-1].arrival, []
    for draw in range(draws):
        factor = 1 - SPEED + 2 * SPEED * draw / (draws - 1)
        runs.append(split(rows, replace(engine, **{n: getattr(engine, n) * factor for n in CONSTANTS}), targets, draw, start, end, waiting))
    victims = {}
    for victim in sorted({r.tenant for r in judged}):
        parts = {t: fmean(run[victim][t] for run in runs) for t in runs[0][victim]}
        seen = [r.ttft for r in judged if r.tenant == victim and r.ttft is not None]
        observed, modeled = quantile(seen, 0.95) if seen else None, sum(parts.values())
        answer = decide(parts, victim)
        level = modeled if observed is None else observed
        if level <= targets[victim]:
            answer = "OK"
        elif observed is not None and observed > NON_LOAD_FACTOR * modeled + NON_LOAD_S:
            answer = "NON_LOAD"
        elif sum(decide(run[victim], victim) == answer for run in runs) < AGREE * draws:
            answer = "UNSURE"
        victims[victim] = {"answer": answer, "observed_ttft_p95_s": observed, "modeled_ttft_p95_s": modeled,
                           "target_s": targets[victim], "own_s": parts[victim],
                           "rise_s": {t: v for t, v in parts.items() if t != victim}}
    return {"status": "MODELED", "method": "f3-v5", "waits_for_answers": sorted(waiting), "victims": victims}


def read_log(path: Path) -> list[Timed]:
    """As in v4, with the time each answer ended."""
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        if r.get("status") == "ok" and str(r.get("probe", "0")) == "0" and r.get("prompt_tokens") and r.get("output_tokens"):
            finish = r["ts_start"] + r["e2e_s"] if r.get("e2e_s") is not None else None
            rows.append(Timed(r["group"], r["ts_start"], r["prompt_tokens"], r["output_tokens"], r.get("ttft_s"), finish))
    return rows
