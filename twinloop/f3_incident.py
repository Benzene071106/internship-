"""F3 v4: name the tenant that made one tenant slow, from the request log of the incident.

The log's requests are replayed on the step-by-step server model (`enginesim`) with every subset of the other tenants.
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
from statistics import median

from enginesim import Engine, Request, quantile, simulate
from twinloop.f3_blame import interference

SEEDS = 5                # replays per subset; a few ms of arrival jitter moves TTFT by up to a second on the B200
JITTER_S = 0.004
MARGIN = 0.10            # the largest part must lead the next by this share of the total, else UNSURE
NON_LOAD_FACTOR, NON_LOAD_S = 1.6, 1.5   # observed above factor * modeled + seconds: load does not explain it
SENSITIVITY = (0.8, 1.25)
MAX_TENANTS = 8


@dataclass(frozen=True)
class B200(Engine):
    """`Engine` charges a step without prompt tokens as if it also read prompts, about three times too much. These two
    constants are read from the 18 December fairness logs (23.4 ms at 136 running requests to 54.2 ms at 512)."""
    decode_only_step_s: float = 0.0125
    decode_only_s: float = 82e-6

    def step_time(self, prompt, generating, context):
        if prompt == 0:
            return self.decode_only_step_s + generating * self.decode_only_s
        return super().step_time(prompt, generating, context)


CONSTANTS = ("step_s", "token_s", "decode_s", "decode_only_step_s", "decode_only_s")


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


def replayer(rows: list[Logged], engine: Engine, seeds: int = SEEDS):
    """subset of tenants -> {tenant: TTFT p95}, the median over jittered replays."""
    def ttft(subset):
        runs = {tenant: [] for tenant in subset}
        for seed in range(seeds):
            random = Random(seed)
            jitter = [random.uniform(0, JITTER_S) for _ in rows]
            results = simulate([Request(r.arrival + j, r.prompt, r.output, r.tenant)
                                for r, j in zip(rows, jitter) if r.tenant in subset], engine)
            for tenant in subset:
                runs[tenant].append(quantile([r.ttft for r in results if r.request.tenant == tenant], 0.95))
        return {tenant: median(values) for tenant, values in runs.items()}
    return ttft


def split(rows, engine, targets, seeds=SEEDS):
    """{victim: {tenant: seconds}}. The victim's own entry is its TTFT p95 alone on the server; the parts add up."""
    tenants = sorted({r.tenant for r in rows})
    ttft = replayer(rows, engine, seeds)
    if len(tenants) == 1:
        return {tenants[0]: ttft(frozenset(tenants))}
    matrix = interference(tenants, ttft, targets)
    return {v: {v: matrix["solo_ttft_p95_s"][v], **matrix["rise_s"][v]} for v in tenants}


def explain(rows: Iterable[Logged], targets: dict[str, float], engine: B200 = B200(), seeds: int = SEEDS) -> dict:
    """One answer per tenant: OK, SELF, NON_LOAD, UNSURE, or the name of the tenant that slowed it down."""
    rows = sorted(rows, key=lambda r: r.arrival)
    tenants = {r.tenant for r in rows}
    if not rows or len(tenants) > MAX_TENANTS:
        raise ValueError(f"F3 needs requests from 1 to {MAX_TENANTS} tenants")
    if any(not isfinite(targets.get(t, float("nan"))) or targets[t] <= 0 for t in tenants):
        raise ValueError("Every tenant needs a positive TTFT target")
    base = split(rows, engine, targets, seeds)
    scaled = [split(rows, replace(engine, **{name: getattr(engine, name) * factor for name in CONSTANTS}), targets, seeds)
              for factor in SENSITIVITY]
    victims = {}
    for victim, parts in base.items():
        seen = [r.ttft for r in rows if r.tenant == victim and r.ttft is not None]
        observed, modeled = quantile(seen, 0.95) if seen else None, sum(parts.values())
        answer = decide(parts, victim)
        level = modeled if observed is None else observed
        if level <= targets[victim]:
            answer = "OK"
        elif observed is not None and observed > NON_LOAD_FACTOR * modeled + NON_LOAD_S:
            answer = "NON_LOAD"
        elif any(decide(other[victim], victim) != answer for other in scaled):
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
    engine = B200(max_num_seqs=args.max_num_seqs, kv_tokens=args.kv_tokens)
    print(json.dumps(explain(rows, targets, engine), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
