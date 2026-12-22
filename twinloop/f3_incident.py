"""F3 v4: name the tenant that made one tenant slow, from the request log of the incident.

The log's requests are replayed on the step-by-step server model (`enginesim`) with every subset of the other tenants, many
times, with small changes in arrival times and server speed.
The rise in the victim's TTFT p95 is split among them with Shapley shares; what is left when they are all gone is the
victim's own. The observed TTFT is used for one thing: a slowdown much larger than the model gives for the whole load
is reported as not caused by load.
"""
import argparse
from collections.abc import Iterable
from dataclasses import dataclass, replace
import json
from math import isfinite
from pathlib import Path
from random import Random
from statistics import fmean

from enginesim import Engine, Request, quantile, simulate
from twinloop.f3_blame import interference

DRAWS = 21               # replays; a few ms or a few percent of speed moves TTFT by up to a second on the B200
JITTER_S = 0.004
MARGIN = 0.10            # the largest part must lead the next by this share of the total, else UNSURE
NON_LOAD_FACTOR, NON_LOAD_S = 1.6, 1.5   # observed above factor * modeled + seconds: load does not explain it
SPEED = 0.10             # each replay's server is up to this much slower or faster than the model
AGREE = 0.5              # share of the replays that must give the same answer, else UNSURE
MAX_TENANTS = 5          # the work doubles with each tenant; two seconds is all the live view has


CONSTANTS = ("step_s", "token_s", "unaligned_token_s", "decode_s", "decode_context_s", "slow_token_s", "generate_s",
             "generate_request_s", "context_s", "ingest_s", "ingest_token_s")


@dataclass(frozen=True)
class Logged:
    tenant: str
    arrival: float
    prompt: int
    output: int
    ttft: float | None = None


def decide(parts: dict[str, float], victim: str) -> str:
    """The largest part of the victim's TTFT: a tenant's name, SELF, or UNSURE when two parts are close."""
    ranked = sorted(parts.items(), key=lambda item: -item[1])
    total = sum(max(0.0, value) for value in parts.values())
    if len(ranked) > 1 and ranked[0][1] - ranked[1][1] < MARGIN * total:
        return "UNSURE"
    return "SELF" if ranked[0][0] == victim else ranked[0][0]


def split(rows, engine, targets, seed):
    """One replay per subset, all with the same arrival jitter: {victim: {tenant: seconds}}.

    The victim's own entry is its TTFT p95 alone on the server; the parts add up to its TTFT p95 with everyone."""
    random = Random(seed)
    requests = [Request(r.arrival + random.uniform(0, JITTER_S), r.prompt, r.output, r.tenant) for r in rows]
    tenants = sorted({r.tenant for r in rows})

    def ttft(subset):
        results = simulate([r for r in requests if r.tenant in subset], engine)
        return {t: quantile([r.ttft for r in results if r.request.tenant == t], 0.95) for t in subset}

    if len(tenants) == 1:
        return {tenants[0]: ttft(frozenset(tenants))}
    matrix = interference(tenants, ttft, targets)
    return {v: {v: matrix["solo_ttft_p95_s"][v], **matrix["rise_s"][v]} for v in tenants}


def explain(rows: Iterable[Logged], targets: dict[str, float], engine: Engine = Engine(), draws: int = DRAWS) -> dict:
    """One answer per tenant: OK, SELF, NON_LOAD, UNSURE, or the name of the tenant that slowed it down."""
    rows = sorted(rows, key=lambda r: r.arrival)
    tenants = {r.tenant for r in rows}
    if not rows or len(tenants) > MAX_TENANTS:
        raise ValueError(f"F3 needs requests from 1 to {MAX_TENANTS} tenants")
    if any(not isfinite(targets.get(t, float("nan"))) or targets[t] <= 0 for t in tenants):
        raise ValueError("Every tenant needs a positive TTFT target")
    runs = []
    for draw in range(draws):
        factor = 1 - SPEED + 2 * SPEED * draw / (draws - 1)
        runs.append(split(rows, replace(engine, **{n: getattr(engine, n) * factor for n in CONSTANTS}), targets, draw))
    victims = {}
    for victim in sorted(tenants):
        parts = {t: fmean(run[victim][t] for run in runs) for t in runs[0][victim]}
        seen = [r.ttft for r in rows if r.tenant == victim and r.ttft is not None]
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
    return {"status": "MODELED", "method": "f3-v4", "victims": victims}


def read_log(path: Path) -> list[Logged]:
    """Requests the server accepted, from the gateway's JSONL log."""
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        if r.get("status") == "ok" and str(r.get("probe", "0")) == "0" and r.get("prompt_tokens") and r.get("output_tokens"):
            rows.append(Logged(r["group"], r["ts_start"], r["prompt_tokens"], r["output_tokens"], r.get("ttft_s")))
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path, help="gateway.jsonl that covers the incident")
    parser.add_argument("--target", action="append", required=True, metavar="TENANT=SECONDS")
    parser.add_argument("--start", type=float, default=float("-inf"), help="epoch seconds")
    parser.add_argument("--end", type=float, default=float("inf"))
    parser.add_argument("--max-num-seqs", type=int, default=Engine.max_num_seqs)
    parser.add_argument("--kv-tokens", type=int, default=Engine.kv_tokens)
    args = parser.parse_args(argv)
    targets = {name: float(value) for name, _, value in (t.rpartition("=") for t in args.target)}
    rows = [r for r in read_log(args.log) if args.start <= r.arrival < args.end]
    engine = Engine(max_num_seqs=args.max_num_seqs, kv_tokens=args.kv_tokens)
    print(json.dumps(explain(rows, targets, engine), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
