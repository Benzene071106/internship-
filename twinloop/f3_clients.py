"""F3 v6, a candidate next to v4 and v5: long incidents with clients that pause (docs/evidence/f3_v6_prereg.md).

v5 recognises clients that ask again at once. v6 adds two things:
- Clients that read for some seconds before they ask again. Such a team sends less when many of its requests are still
  open. The log is compared with two models, a steady stream and a fixed number of clients, and the better one is replayed.
- The server's real speed. The replay with everybody is compared with the TTFTs in the log, and F3 goes on from the
  speed that fits best.
"""
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, replace
import heapq
from itertools import accumulate
from math import inf, log
from random import Random
from statistics import fmean

from enginesim import Engine, Request, quantile, simulate
from twinloop.f3_blame import interference
from twinloop.f3_incident import AGREE, CONSTANTS, DRAWS, JITTER_S, MAX_TENANTS, NON_LOAD_FACTOR, NON_LOAD_S, decide
from twinloop.f3_loop import LEAD_S, Timed, waits_for_answers

GAIN = 5.0            # the fixed number of clients must be this much more likely (natural log) than a steady stream
MIN_REQUESTS, MIN_SECONDS, MAX_BINS = 30, 20, 200
MAX_PAUSE_S = 60.0    # clients that pause longer look like a steady stream
SPEEDS = tuple(0.8 + 0.04 * i for i in range(11))
SPEED = 0.03          # after the fit, each replay's server is up to this much slower or faster


@dataclass(frozen=True)
class Clients:
    count: int
    ramp_s: float     # they start one after the other over this time


def find_clients(rows: list[Timed]) -> Clients | None:
    """The number of clients behind one team's requests, or None if a steady stream explains them about as well."""
    first, last = min(r.arrival for r in rows), max(r.arrival for r in rows)
    length = last - first
    if len(rows) < MIN_REQUESTS or length < MIN_SECONDS:
        return None
    bins = min(MAX_BINS, int(length))
    width, sent, still_open, whole = length / bins, [0] * bins, [0.0] * bins, [0] * (bins + 1)
    for r in rows:
        begin = (r.arrival - first) / width
        end = bins if r.finish is None else min(bins, (r.finish - first) / width)
        i, j = min(bins - 1, int(begin)), min(bins - 1, int(end))
        sent[i] += 1
        if i == j:
            still_open[i] += end - begin
        else:  # `whole` counts the bins in between
            still_open[i] += i + 1 - begin
            still_open[j] += end - j
            whole[i + 1] += 1
            whole[j] -= 1
    still_open = [a + b for a, b in zip(still_open, accumulate(whole))]
    middle = [(k + 0.5) / bins for k in range(bins)]

    def likelihood(rates):
        expected = [max(rate, 1e-3) * width for rate in rates]
        return sum(n * log(e) for n, e in zip(sent, expected)) - sum(expected)
    stream = max(likelihood([len(rows) / length * (1 + slope / 5 * (2 * m - 1)) for m in middle]) for slope in range(-5, 6))
    best, found = stream + GAIN, None
    for ramp in (0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7):
        for factor in (1.0, 1.03, 1.07, 1.12, 1.2, 1.35, 1.6, 2, 3, 5):
            count = max(1.0, max(still_open) * factor)
            new = [count / (ramp * length) if m < ramp else 0.0 for m in middle]
            idle = [max(0.0, count * (min(1.0, m / ramp) if ramp else 1.0) - busy) for m, busy in zip(middle, still_open)]
            pause = sum(idle) * width / max(1.0, len(rows) - sum(new) * width)
            for change in (0.7, 1.0, 1.4):
                seconds = max(pause * change, 0.05)
                if (value := likelihood([a + b / seconds for a, b in zip(new, idle)])) > best:
                    best, found = value, Clients(round(count), ramp * length) if seconds <= MAX_PAUSE_S else None
    return found


def chains(rows: list[Timed], clients: Clients | None, seed: int) -> list[list[tuple[Timed, float]]]:
    """One list per client: its requests, each with the pause since the answer before it.

    Without `clients`, a request belongs to the client that was answered last. With it, to any client that is idle."""
    random, out, busy, idle = Random(seed), [], [], []
    for number, row in enumerate(rows):
        while busy and busy[0][0] <= row.arrival:
            idle.append(heapq.heappop(busy)[2])
        started = 0
        if clients:
            started = clients.count
            if clients.ramp_s:
                started = min(started, 1 + int((row.arrival - rows[0].arrival) / clients.ramp_s * clients.count))
        if idle and len(out) >= started:
            if clients:
                at = random.randrange(len(idle))
                idle[at], idle[-1] = idle[-1], idle[at]
            chain = idle.pop()
            chain.append((row, row.arrival - chain[-1][0].finish))
        else:
            out.append(chain := [(row, 0.0)])
        heapq.heappush(busy, (inf if row.finish is None else row.finish, number, chain))
    return out


class Replay:
    """The incident once more, with any subset of the teams."""

    def __init__(self, rows, engine, seed, start, teams):
        random = Random(seed)
        self.rows, self.engine, self.seed, self.start, self.end = rows, engine, seed, start, rows[-1].arrival
        self.shift = {id(r): random.uniform(0, JITTER_S) for r in rows}
        self.chains = {t: chains([r for r in rows if r.tenant == t], clients, seed) for t, clients in teams.items()}
        self.pauses = {t: [p for chain in own for _, p in chain[1:]] or [0.0] for t, own in self.chains.items()}

    def ttft(self, subset):
        random, follow = Random(self.seed), {}
        requests = [Request(r.arrival + self.shift[id(r)], r.prompt, r.output, r.tenant)
                    for r in self.rows if r.tenant in subset and r.tenant not in self.chains]
        for tenant in sorted(set(self.chains) & set(subset)):
            for chain in self.chains[tenant]:
                row = chain[0][0]
                request = Request(row.arrival + self.shift[id(row)], row.prompt, row.output, tenant)
                requests.append(request)
                follow[id(request)] = (request, chain, 0)  # keeps the request alive, so that its id stays its own

        def ask_again(result):
            if id(result.request) not in follow:
                return None
            _, chain, at = follow.pop(id(result.request))
            row, pause = chain[at + 1] if at + 1 < len(chain) else (chain[-1][0], random.choice(self.pauses[result.request.tenant]))
            if result.finish + pause > self.end:
                return None
            request = Request(result.finish + pause, row.prompt, row.output, row.tenant)
            follow[id(request)] = (request, chain, min(at + 1, len(chain) - 1))
            return request
        times = defaultdict(list)
        for r in simulate(requests, self.engine, on_finish=ask_again if follow else None):
            if r.request.arrival >= self.start:
                times[r.request.tenant].append(r.ttft)
        return {t: quantile(times[t], 0.95) if times[t] else 0.0 for t in subset}


def recognise(by_tenant: dict[str, list[Timed]]) -> dict[str, Clients | None]:
    """The teams that are a number of clients. None: they ask again at once."""
    teams = {}
    for tenant, own in by_tenant.items():
        if waits_for_answers(own):
            teams[tenant] = None
        elif clients := find_clients(own):
            teams[tenant] = clients
    return teams


def explain(rows: Iterable[Timed], targets: dict[str, float], engine: Engine = Engine(), start: float = -inf, draws: int = DRAWS,
            recognise=recognise) -> dict:
    """One answer per team about the requests from `start` on, as in v4. Earlier rows say what the server was doing by then."""
    rows = sorted((r for r in rows if r.arrival >= start - LEAD_S), key=lambda r: r.arrival)
    judged, by_tenant = [r for r in rows if r.arrival >= start], defaultdict(list)
    for r in rows:
        by_tenant[r.tenant].append(r)
    if not judged or len(by_tenant) > MAX_TENANTS:
        raise ValueError(f"F3 needs requests from 1 to {MAX_TENANTS} tenants")
    if any(not 0 < targets.get(t, 0.0) < inf for t in by_tenant):
        raise ValueError("Every tenant needs a positive TTFT target")
    teams = recognise(by_tenant)
    observed = {t: quantile(seen, 0.95) for t in by_tenant if (seen := [r.ttft for r in judged if r.tenant == t and r.ttft is not None])}

    def server(factor):
        return replace(engine, **{n: getattr(engine, n) * factor for n in CONSTANTS})

    def misfit(factor):
        """How far the replay with everybody is from the log, as a mean of log ratios. 0.3 s keeps short waits from ruling."""
        total = 0.0
        for seed in range(3):
            modeled = Replay(rows, server(factor), seed, start, teams).ttft(by_tenant)
            total += fmean(abs(log((modeled[t] + 0.3) / (seen + 0.3))) for t, seen in observed.items())
        return total
    speed, runs = min(SPEEDS, key=misfit) if observed else 1.0, []
    for draw in range(draws):
        replay = Replay(rows, server(speed - SPEED + 2 * SPEED * draw / (draws - 1)), draw, start, teams)
        if len(by_tenant) == 1:
            runs.append({t: replay.ttft({t}) for t in by_tenant})
            continue
        matrix = interference(by_tenant, replay.ttft, targets)
        runs.append({v: {v: matrix["solo_ttft_p95_s"][v], **matrix["rise_s"][v]} for v in by_tenant})
    victims = {}
    for victim in sorted({r.tenant for r in judged}):
        parts = {t: fmean(run[victim][t] for run in runs) for t in runs[0][victim]}
        seen, modeled = observed.get(victim), sum(parts.values())
        answer = decide(parts, victim)
        if (modeled if seen is None else seen) <= targets[victim]:
            answer = "OK"
        elif seen is not None and seen > NON_LOAD_FACTOR * modeled + NON_LOAD_S:
            answer = "NON_LOAD"
        elif sum(decide(run[victim], victim) == answer for run in runs) < AGREE * draws:
            answer = "UNSURE"
        victims[victim] = {"answer": answer, "observed_ttft_p95_s": seen, "modeled_ttft_p95_s": modeled, "target_s": targets[victim],
                           "own_s": parts[victim], "rise_s": {t: v for t, v in parts.items() if t != victim}}
    return {"status": "MODELED", "method": "f3-v6", "server_time_factor": round(speed, 2),
            "clients": {t: "ask again at once" if c is None else c.count for t, c in teams.items()}, "victims": victims}
