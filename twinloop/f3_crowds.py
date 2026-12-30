"""F3 v7, a candidate next to v6: crowds of clients that grow slowly (docs/evidence/f3_v7_prereg.md).

v6 guesses how many clients there are and how fast they came, on a coarse grid. If almost all of them wait and only a few
pause, a small error there hides the crowd, and F3 replays it as a steady stream. v7 does not guess: every answer in the
log brings its client back after a pause, so the requests that no answer explains are the new clients.
Everything else is v6.
"""
from collections.abc import Iterable
from math import exp, inf, log

from enginesim import Engine
from twinloop import f3_clients
from twinloop.f3_clients import MAX_BINS, MIN_REQUESTS, MIN_SECONDS, Clients
from twinloop.f3_incident import DRAWS
from twinloop.f3_loop import Timed

GAIN = 3.0                                          # a crowd must be this much more likely (natural log) than a stream
PAUSES_S = tuple(0.05 * 1.5 ** i for i in range(18))  # up to 49 s
MAX_CHANGES, CHANGE_COST = 4, 3.0                   # a stream may change its rate this often, each time at this cost


def likelihood(sent, expected):
    return sum(n * log(e) - e for n, e in zip(sent, expected))


def stream(sent: list[int], least: float) -> float:
    """How well a stream explains the requests per bin: its rate rises or falls steadily, or changes suddenly."""
    bins, whole, before = len(sent), sum(sent), [0]
    for n in sent:
        before.append(before[-1] + n)
    best = max(likelihood(sent, [max(least, whole / bins * (1 + slope / 5 * (2 * (k + 0.5) / bins - 1))) for k in range(bins)])
               for slope in range(-5, 6))

    def piece(a, b):
        n = before[b] - before[a]
        mean = max(n / (b - a), least)
        return n * log(mean) - mean * (b - a)
    cuts, total = [0, bins], piece(0, bins)
    for changes in range(1, MAX_CHANGES + 1):
        gain, cut = max(((piece(a, m) + piece(m, b) - piece(a, b), m) for a, b in zip(cuts, cuts[1:]) for m in range(a + 1, b)), default=(0, 0))
        if gain <= 0:
            break
        total, cuts = total + gain, sorted([*cuts, cut])
        best = max(best, total - CHANGE_COST * changes)
    return best


def returning(ends: list[float], bins: int, pause: float) -> list[float]:
    """How many clients come back in each bin, if each pauses `pause` bins on average after its answer."""
    out, idle, stay, i = [], 0.0, exp(-1 / pause), 0
    for k in range(bins):
        back, late = idle * (1 - stay), 0.0
        while i < len(ends) and ends[i] < k + 1:
            waits = exp(-(k + 1 - ends[i]) / pause)
            back, late, i = back + 1 - waits, late + waits, i + 1
        out.append(back)
        idle = idle * stay + late
    return out


def find_crowd(rows: list[Timed]) -> Clients | None:
    """The clients behind one team's requests, or None if a stream explains them about as well."""
    first, last = min(r.arrival for r in rows), max(r.arrival for r in rows)
    if len(rows) < MIN_REQUESTS or last - first < MIN_SECONDS:
        return None
    bins = min(MAX_BINS, int(last - first))
    width, sent = (last - first) / bins, [0] * bins
    for r in rows:
        sent[min(bins - 1, int((r.arrival - first) / width))] += 1
    ends, least = sorted((r.finish - first) / width for r in rows if r.finish is not None and r.finish < last), 1e-3 * width
    best, found = stream(sent, least) + GAIN, None
    ramps = sorted({1, 2, 3, 4, 6, 8, *(max(1, round(bins * i / 40)) for i in range(1, 37))})
    for pause in PAUSES_S:
        back = returning(ends, bins, pause / width)
        count, rest = max(1.0, len(rows) - sum(back)), [0.0]
        for n, b in zip(reversed(sent), reversed(back)):
            rest.append(rest[-1] + n * log(max(b, least)) - b)  # from the end: nobody new comes any more
        for ramp in ramps:
            if ramp <= bins and (value := likelihood(sent[:ramp], [b + count / ramp for b in back]) + rest[bins - ramp]) > best:
                best, found = value, Clients(round(count), ramp * width if ramp > 1 else 0.0)
    return found


def recognise(by_tenant: dict[str, list[Timed]]) -> dict[str, Clients | None]:
    """As in v6, but the new way comes first."""
    return f3_clients.recognise(by_tenant) | {t: crowd for t, own in by_tenant.items() if (crowd := find_crowd(own))}


def explain(rows: Iterable[Timed], targets: dict[str, float], engine: Engine = Engine(), start: float = -inf, draws: int = DRAWS) -> dict:
    return f3_clients.explain(rows, targets, engine, start, draws, recognise) | {"method": "f3-v7"}
