"""What limit would end this overload? Replay the last minutes of the Gateway's log on the simulated server, once as it was
and once for each of a few limits on the heaviest team. This proposes; a person approves, and incidents/runner.py applies.

`compare` answers for steady loads up to 30 requests per second. A flood is far beyond that, so this replays the arrivals
that really came, as shadow mode does, and its answer has its own name: it is never the PASS of a checked region.
See docs/remediation.md.
"""
from __future__ import annotations

from statistics import median
from typing import Iterable, Mapping

from enginesim import Engine, quantile
from twinloop.f2_v4 import OUTPUT, PROMPT, UPPER_Q, load_config
from twinloop.models import Models
from twinloop.policy_changes import SETTINGS
from twinloop.policy_sim import Policy, Unsettled, dispatch
from twinloop.studio import model_status

HELPS, UNSURE, NO_HELP = "REPLAY HELPS", "REPLAY UNSURE", "REPLAY DOES NOT HELP"
WINDOW_S = 300.0
SHARES = (0.5, 0.25, 0.12, 0.06, 0.03)  # of the requests that the heaviest team had running at once
NEARBY = (0.9, 1.0, 1.1)  # of a limit: one that helps only by luck of the exact number is no advice
ENOUGH = 20  # answered requests of a team, for a p95


def peak(rows: Iterable[Mapping]) -> int:
    """The most requests that were running at once."""
    running = most = 0
    for _, step in sorted([(r["ts_start"], 1) for r in rows] + [(r["ts_start"] + r["e2e_s"], -1) for r in rows]):
        running += step
        most = max(most, running)
    return most


def recent(rows: Iterable[Mapping], window_s: float) -> tuple[list[tuple], dict[str, list], str]:
    """The arrivals of the last `window_s` seconds of the log, each team's answered requests, and the heaviest team.
    A rejected request has no lengths in the log, so it gets its team's medians."""
    rows = [r for r in rows if str(r.get("probe", "0")) == "0"]
    if not rows:
        raise ValueError("the log has no requests")
    end = max(r["ts_start"] for r in rows)
    rows, served = [r for r in rows if r["ts_start"] > end - window_s], {}
    for r in rows:
        if r.get("status") == "ok" and r.get("prompt_tokens") and r.get("output_tokens") and r.get("ttft_s") and r.get("e2e_s"):
            served.setdefault(r["group"], []).append(r)
    usual = {name: tuple(round(median(r[key] for r in mine)) for key in ("prompt_tokens", "output_tokens")) for name, mine in served.items()}
    arrivals = [(r["ts_start"], r.get("prompt_tokens") or usual[r["group"]][0], r.get("output_tokens") or usual[r["group"]][1], r["group"])
                for r in rows if r["group"] in usual]
    if len(usual) < 2:
        raise ValueError("fewer than two teams got answers, so a limit would protect nobody else")
    outside = sum(not (PROMPT[0] <= prompt <= PROMPT[1] and OUTPUT[0] <= output <= OUTPUT[1]) for _, prompt, output, _ in arrivals)
    if outside > 0.05 * len(arrivals):
        raise ValueError(f"{outside} of {len(arrivals)} requests are longer or shorter than the twin was measured for")
    tokens = dict.fromkeys(usual, 0)
    for _, prompt, output, name in arrivals:
        tokens[name] += prompt + output
    return arrivals, served, max(tokens, key=tokens.get)


def advise(models: Models, live: Mapping, rows: Iterable[Mapping], settings: Mapping, targets: Mapping[str, float],
           window_s: float = WINDOW_S) -> dict:
    """`chosen` is the highest limit with which every other team would have kept its first-token target, with the twin's
    widest margins, or None. None too when no other team missed its target: a limit would then only cost requests."""
    status, model = model_status(models, live), models.in_use()
    if status["state"] == "DRIFT":
        raise ValueError("the model has drifted from the server, so it gives no advice")
    engine, margins = (model["engine"], model["margins"]) if model else (Engine(), load_config()["margins"]["light"])
    low, high = margins["ttft"]
    arrivals, served, heaviest = recent(rows, window_s)
    others = {name: targets[name] for name, mine in served.items() if name != heaviest and name in targets and len(mine) >= ENOUGH}
    measured = {name: quantile([r["ttft_s"] for r in served[name]], 0.95) for name in others}
    today = {key: settings.get(key) for key in SETTINGS}
    limits, running = dict(today["group_limits"] or {}), peak(served[heaviest])
    now = limits.get(heaviest, running)
    tried = []
    for limit in sorted({max(1, round(min(now, running) * share)) for share in SHARES} - {now}, reverse=True):
        waits, mine = {name: [] for name in others}, []
        try:
            for near in sorted({max(1, round(limit * scale)) for scale in NEARBY}):
                done = dispatch(arrivals, Policy.from_settings("near", {**today, "group_limits": {**limits, heaviest: near}}), engine)
                for name in others:
                    values = [r.first_token - row[0] for row, r in done if r and row[3] == name]
                    waits[name] += [(quantile(values, 0.95) * low, quantile(values, UPPER_Q) * high)] if values else []
                mine += [r is not None for row, r in done if row[3] == heaviest]
        except Unsettled:
            continue
        spans = {name: (min(a for a, _ in found), max(b for _, b in found)) for name, found in waits.items() if found}
        verdict = (HELPS if all(spans[name][1] <= others[name] for name in spans) and len(spans) == len(others)
                   else NO_HELP if any(spans[name][0] > others[name] for name in spans) else UNSURE)
        policy = Policy.from_settings(f"limit {heaviest} to {limit}", {**today, "group_limits": {**limits, heaviest: limit}})
        tried.append({"policy": policy, "limit": limit, "verdict": verdict, "ttft_p95_s": spans, "served": sum(mine) / len(mine)})
    missed = sorted(name for name in others if measured[name] > others[name])
    chosen = next((t for t in tried if t["verdict"] == HELPS), None) if missed else None
    return {"kind": "MODELED", "heaviest": heaviest, "running": running, "missed": missed, "measured_ttft_p95_s": measured,
            "targets": others, "tried": tried, "chosen": chosen, "model": status}


def explain(found: Mapping) -> str:
    """One paragraph for the person who has to decide."""
    if not found["missed"]:
        return f"No team but {found['heaviest']} missed its first-token target, so there is nothing to protect."
    slow = ", ".join(f"{name} waited {found['measured_ttft_p95_s'][name]:.1f} s (target {found['targets'][name]:g} s)" for name in found["missed"])
    if not found["chosen"]:
        return f"{slow}. In the replay no limit on {found['heaviest']} surely helps."
    chosen = found["chosen"]
    ranges = ", ".join(f"{name} {lower:.1f} to {upper:.1f} s" for name, (lower, upper) in chosen["ttft_p95_s"].items())
    return (f"{slow}. MODELED: with {found['heaviest']} limited to {chosen['limit']} requests at a time (it had {found['running']}), "
            f"the slowest 5% would wait {ranges}, and {chosen['served']:.0%} of {found['heaviest']}'s requests would be served.")
