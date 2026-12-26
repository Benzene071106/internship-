"""Shadow mode: predict what the server has just done, compare, and decide nothing.

The accepted requests of the Gateway's log are replayed on the simulated server. The real arrivals and lengths go in, so
a busier day is no error of the model. What is left over is a server that behaves differently from the model.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping

from enginesim import Engine, quantile
from twinloop.f2_v4 import OUTPUT, PROMPT, load_config
from twinloop.policy_sim import Policy, dispatch
from twinloop.telemetry import Hole, hole_in, read_log

MIN_REQUESTS = 100  # fewer have no stable p95
WINDOW_S = 300.0
FULL = 0.8  # share of the KV cache that the requests in flight need when finished; above it nothing is judged
MAX_OUTSIDE = 0.05  # a window with more requests outside the measured lengths is not scored


@dataclass(frozen=True)
class Served:
    team: str
    arrival: float
    prompt: int
    output: int
    ttft: float
    finish: float


def read_served(paths: Iterable[Path]) -> list[Served]:
    return answered(read_log(paths)[0])


def answered(log: Iterable[Mapping]) -> list[Served]:
    """Requests that the server answered, in order of arrival."""
    rows, replicas = [], set()
    for r in log:
        if (r.get("status") == "ok" and str(r.get("probe", "0")) == "0" and r.get("prompt_tokens") and r.get("output_tokens")
                and r.get("ttft_s") and r.get("e2e_s")):
            rows.append(Served(r["group"], r["ts_start"], r["prompt_tokens"], r["output_tokens"], r["ttft_s"], r["ts_start"] + r["e2e_s"]))
            replicas.add(r.get("replica"))
    if len(replicas) > 1:
        raise ValueError("the log has requests from more than one replica: give one replica's requests at a time")
    return sorted(rows, key=lambda r: (r.arrival, r.team))


def segments(rows: Iterable[Served]) -> list[list[Served]]:
    """Cut wherever nothing was running, so that every replay starts with an empty server, as the real one did."""
    out, busy_until = [], float("-inf")
    for row in sorted(rows, key=lambda r: r.arrival):
        if row.arrival > busy_until:
            out.append([])
        out[-1].append(row)
        busy_until = max(busy_until, row.finish)
    return out


def peak_loads(rows: Iterable[Served], kv_tokens: int, window) -> dict[int, float]:
    """Per window: the largest share of the KV cache that the requests in flight would have needed. Read from the log, not
    from the replay: a wrong model must not decide which windows it is judged on."""
    events = sorted([(r.arrival, 1, r.prompt + r.output) for r in rows] + [(r.finish, 0, r.prompt + r.output) for r in rows])
    held, peaks, last = 0, {}, None
    for now, starts, tokens in events:
        number = window(now)
        for passed in range(number if last is None else last + 1, number + 1):
            peaks[passed] = held / kv_tokens  # what was in flight when this window began
        held, last = held + (tokens if starts else -tokens), number
        peaks[number] = max(peaks[number], held / kv_tokens)
    return peaks


def shadow(rows: Iterable[Served], engine: Engine, margins: dict | None = None, *, policy: Policy = Policy(),
           window_s: float = WINDOW_S, min_requests: int = MIN_REQUESTS, holes: Iterable[Hole] = ()) -> list[dict]:
    """One pair per team and window with enough requests: the predicted and the observed TTFT p95.

    `policy`: only its fair queue matters, because a rejected request never reached the server.
    `holes`: times for which the log has lost rows. A window that touches one is not scored."""
    low, high = (margins or load_config()["margins"]["light"])["ttft"]
    queue_only = Policy(policy.name, {}, policy.fair_queue)
    parts = segments(rows)
    if not parts:
        return []
    begin = parts[0][0].arrival

    def window(at):
        return int((at - begin) // window_s)

    windows, peaks = {}, peak_loads([r for part in parts for r in part], engine.kv_tokens, window)
    for segment in parts:
        ordered = sorted(segment, key=lambda r: (r.arrival, r.prompt, r.output, r.team))
        done = [r for _, r in dispatch([(r.arrival, r.prompt, r.output, r.team) for r in ordered], queue_only, engine)]
        for real, model in zip(ordered, done):
            windows.setdefault(window(real.arrival), []).append((real, model))
    pairs = []
    for number, inside in sorted(windows.items()):
        strange = sum(not (PROMPT[0] <= r.prompt <= PROMPT[1] and OUTPUT[0] <= r.output <= OUTPUT[1]) for r, _ in inside)
        load, reason = peaks[number], None
        if hole := hole_in(holes, begin + number * window_s, begin + (number + 1) * window_s):
            reason = f"the log is not complete here: {hole}"
        elif strange > MAX_OUTSIDE * len(inside):
            reason = f"{strange} of {len(inside)} requests have lengths that were never measured"
        elif load > FULL:
            reason = "the server was nearly full, where a model that is a few percent off can be wrong many times over"
        for team in sorted({r.team for r, _ in inside}):
            mine = [(r, m) for r, m in inside if r.team == team]
            if len(mine) < min_requests:
                continue
            predicted = quantile([m.first_token - r.arrival for r, m in mine], 0.95)
            observed = quantile([r.ttft for r, _ in mine], 0.95)
            pairs.append({"start": begin + number * window_s, "team": team, "requests": len(mine), "predicted": predicted,
                          "lower": predicted * low, "upper": predicted * high, "observed": observed,
                          "inside": predicted * low <= observed <= predicted * high,
                          "load": load, "outside": reason})
    return pairs
