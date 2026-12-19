"""Explain simulated TTFT SLO excess with exact Shapley attribution."""
import argparse
from collections.abc import Callable, Iterable
from itertools import combinations
import json
from math import comb, fsum, isclose, isfinite
from pathlib import Path

from twinpipe.contracts import Mechanism, Policy
from twinpipe.outcomes import SLOs
from twinpipe.simulator import simulate
from twinpipe.traffic import load_traffic


def attribute(groups: Iterable[str], excess: Callable[[frozenset[str], float], float]) -> dict:
    """Evaluate each coalition once per load and preserve signed contributions."""
    players = tuple(sorted(groups))
    if len(set(players)) != len(players):
        raise ValueError("Group names must be unique")
    coalitions = [frozenset(items) for size in range(len(players) + 1)
                  for items in combinations(players, size)]
    full = frozenset(players)
    apportioned = {}
    total = baseline = 0.0
    for scale in (1.0, 0.9, 1.1):
        values = {coalition: excess(coalition, scale) for coalition in coalitions}
        if any(not isfinite(value) or value < 0 for value in values.values()):
            raise ValueError("Coalition excess must be finite and nonnegative")
        if scale == 1.0:
            total, baseline = values[full], values[frozenset()]
            if baseline > 0:
                return {"status": "NON_LOAD_CAUSE", "excess_s": total, "non_load_excess_s": baseline,
                        "shares_s": None, "confidence": None,
                        "explanation": "The model predicts an SLO breach even with all tenant traffic removed."}
        apportioned[scale] = {
            player: fsum(
                (values[coalition | {player}] - values[coalition])
                / (len(players) * comb(len(players) - 1, len(coalition)))
                for coalition in coalitions if player not in coalition
            )
            for player in players
        }

    def rank(shares):
        return tuple(0 if isclose(shares[a], shares[b], abs_tol=1e-12)
                     else 1 if shares[a] > shares[b] else -1 for a, b in combinations(players, 2))

    shares = apportioned[1.0]
    stable = all(rank(other) == rank(shares) for other in apportioned.values())
    return {"status": "MODELED", "excess_s": total, "non_load_excess_s": baseline,
            "shares_s": shares, "confidence": "OK" if stable else "LOW_CONFIDENCE",
            "sensitivity_shares_s": {"minus_10_pct": apportioned[0.9], "plus_10_pct": apportioned[1.1]},
            "explanation": "Shares are modeled changes in worst-group TTFT SLO excess. "
                           + ("Rankings agree under the load perturbations." if stable
                              else "The group ranking changed under a 10% load perturbation.")}


def explain_replay(mechanism, meta, requests, slos):
    targets = {f"{group}/": target for group, target in slos.targets.items()}
    if not targets or any(not isfinite(value) or value <= 0 for value in targets.values()):
        raise ValueError("Positive finite TTFT SLOs are required")
    mapped = []
    for request in requests:
        group = request.tenant if request.tenant in slos.targets else f"{request.tenant}-{request.workload}"
        if group not in slos.targets or not isfinite(request.ts) or request.ts < 0:
            raise ValueError(f"Replay request has an unknown group or invalid timestamp: {request.req_id}")
        mapped.append(request.model_copy(update={"tenant": group, "workload": ""}))
    mapped.sort(key=lambda request: request.ts)
    policy = Policy(name="baseline")
    coalition_slos = SLOs(slos.window_s, targets)

    def excess(coalition, scale):
        selected = [row.model_copy(update={"ts": row.ts / scale}) for row in mapped if row.tenant in coalition]
        if not selected:
            return 0.0
        cohort = meta.model_copy(update={"n_requests": len(selected), "duration_s": meta.duration_s / scale})
        # A coalition cannot have more concurrent requests than its entire cohort.
        # Keep the simulator's existing upper bound for larger replays.
        result = simulate(mechanism, cohort, selected, policy, coalition_slos, runs=1, seed=7,
                          max_c=min(1024, len(selected)))
        if any(group.ttft_p95_s is None or not isfinite(group.ttft_p95_s) for group in result.groups):
            raise ValueError("The simulator has no finite TTFT for a nonempty group")
        return max(0.0, *(group.ttft_p95_s - targets[group.group] for group in result.groups))

    return {"source": meta.source, "mechanism_id": mechanism.mechanism_id,
            **attribute(slos.targets, excess)}


def interference(groups: Iterable[str], ttft: Callable[[frozenset[str]], dict[str, float]],
                 targets: dict[str, float]) -> dict:
    """Directed blame: how much each tenant's load raises each victim's TTFT p95 above its solo level.

    For a victim v, the value of a coalition S of other tenants is ttft(S | {v})[v] - ttft({v})[v].
    Exact Shapley shares over the other tenants split that rise among aggressors. The victim's
    own solo excess over its target is reported separately as self-inflicted."""
    players = tuple(sorted(groups))
    if len(set(players)) != len(players) or len(players) < 2:
        raise ValueError("Need at least two unique groups")
    cache = {}

    def p95(coalition):
        key = frozenset(coalition)
        if key not in cache:
            cache[key] = ttft(key)
            if any(not isfinite(cache[key].get(g, float("nan"))) for g in key):
                raise ValueError("TTFT must be finite for every group in a coalition")
        return cache[key]

    matrix, self_inflicted, solo = {}, {}, {}
    for victim in players:
        others = [g for g in players if g != victim]
        solo[victim] = p95({victim})[victim]
        self_inflicted[victim] = max(0.0, solo[victim] - targets[victim])
        n = len(others)
        matrix[victim] = {
            aggressor: fsum(
                (p95(set(c) | {aggressor, victim})[victim] - p95(set(c) | {victim})[victim])
                / (n * comb(n - 1, len(c)))
                for size in range(n) for c in combinations([g for g in others if g != aggressor], size))
            for aggressor in others
        }
    return {"status": "MODELED", "solo_ttft_p95_s": solo, "self_inflicted_s": self_inflicted,
            "rise_s": matrix,
            "explanation": "rise_s[victim][aggressor] is the modeled rise in the victim's TTFT p95 caused by "
                           "the aggressor's load. Self-inflicted is the victim's excess with no other tenant."}


def interference_replay(mechanism, meta, requests, slos, seed=7, server_cap=None):
    """server_cap: the serving engine's concurrent-sequence limit (vLLM max_num_seqs). Requests beyond it wait."""
    targets = dict(slos.targets)
    if not targets or any(not isfinite(value) or value <= 0 for value in targets.values()):
        raise ValueError("Positive finite TTFT SLOs are required")
    mapped = [r.model_copy(update={"tenant": r.tenant if r.tenant in targets else f"{r.tenant}-{r.workload}",
                                   "workload": ""}) for r in requests]
    if any(r.tenant not in targets for r in mapped):
        raise ValueError("Replay request has an unknown group")
    coalition_slos = SLOs(slos.window_s, {f"{g}/": t for g, t in targets.items()})

    def ttft(coalition):
        selected = sorted((r for r in mapped if r.tenant in coalition), key=lambda r: r.ts)
        cohort = meta.model_copy(update={"n_requests": len(selected)})
        result = simulate(mechanism, cohort, selected, Policy(name="baseline", global_max_inflight=server_cap), coalition_slos, runs=1,
                          seed=seed, max_c=min(1024, len(selected)))
        return {g.group.split("/")[0]: g.ttft_p95_s for g in result.groups}

    return {"source": meta.source, "mechanism_id": mechanism.mechanism_id, **interference(targets, ttft, targets)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mechanism", type=Path, required=True)
    parser.add_argument("--traffic", type=Path, required=True)
    parser.add_argument("--slos", type=Path, default=Path("configs/slos.yaml"))
    parser.add_argument("--interference", action="store_true",
                        help="report directed victim-by-aggressor TTFT rise instead of Shapley excess shares")
    args = parser.parse_args()
    mechanism = Mechanism.model_validate_json(args.mechanism.read_text(encoding="utf-8"))
    meta, requests = load_traffic(args.traffic)
    explain = interference_replay if args.interference else explain_replay
    print(json.dumps(explain(mechanism, meta, requests, SLOs.load(args.slos)), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
