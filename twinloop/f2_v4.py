"""F2 v4: is a proposed load safe for its latency targets? Judged by simulating the server, not by scaling F1.

Three answers instead of two. PASS: even the upper estimate meets the target. RISKY: even the lower estimate misses it.
BORDERLINE: the target lies between the two, so the honest answer is to measure first. Both estimates come from
`enginesim` runs at the proposed load and a few percent around it, times margins that were calibrated on measured cells
(scripts/f2_v4_fit.py, docs/evidence/f2_v4_prereg.md).

A change states its load as `concurrency` (that many clients, all starting together and always busy) or as `rate_per_s`
(requests arriving at random). Real users arrive at random, so prefer the rate.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from functools import lru_cache
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from statistics import median

from b200.loadtest import poisson_schedule
from enginesim import Engine, Request, closed_loop, measured_window, quantile, simulate
from twinloop.preflight import run_preflight

CONFIG = Path(__file__).resolve().parents[1] / "configs" / "f2_v4.json"
DURATION = 240.0
NEARBY = (0.95, 1.0, 1.05)  # loads around the proposal: near the KV limit a few requests change the answer
UPPER_Q = 0.97  # p95 often sits on the steep tail of the opening burst, so the upper estimate reads further out
PROMPT, OUTPUT, MAX_LOAD = (256, 2048), (64, 640), 2.05  # the measured region
SEEDS = (1, 2, 3, 4)  # random arrivals: near capacity the luck of the draw matters more than the load
MAX_RATE = 30.0
TARGETS = {"ttft": "ttft_p95_s", "itl": "itl_p95_s"}


@dataclass(frozen=True)
class Range:
    """Seconds: the simulated p95 and the calibrated range around it."""
    lower: float
    point: float
    upper: float


@lru_cache(maxsize=4096)
def raw_random(prompt: int, output: int, rate: float, engine: Engine) -> dict[str, Range]:
    """Simulated ranges before any margin, for random arrivals. The point is the median over the seeds."""
    points, ends = ({metric: [] for metric in TARGETS} for _ in range(2))
    for scale in NEARBY:
        for seed in SEEDS:
            requests = simulate([Request(offset, prompt, output) for offset, _ in poisson_schedule(rate * scale, DURATION, seed)], engine)
            for metric in TARGETS:
                values = [getattr(r, metric) for r in requests]
                p95 = quantile(values, 0.95)
                ends[metric] += [p95, quantile(values, UPPER_Q)]
                if scale == 1.0:
                    points[metric].append(p95)
    return {metric: Range(min(ends[metric]), median(points[metric]), max(ends[metric])) for metric in TARGETS}


@lru_cache(maxsize=4096)
def raw(prompt: int, output: int, concurrency: int, engine: Engine) -> dict[str, Range]:
    """Simulated ranges before any margin, for a fixed number of clients."""
    point, ends = {}, {metric: [] for metric in TARGETS}
    for level in sorted({max(1, round(concurrency * scale)) for scale in NEARBY} | {concurrency}):
        requests = measured_window(closed_loop([(level, prompt, output)], engine, duration=DURATION), 0, DURATION)
        for metric in TARGETS:
            values = [getattr(r, metric) for r in requests]
            p95 = quantile(values, 0.95)
            ends[metric] += [p95, quantile(values, UPPER_Q)]
            if level == concurrency:
                point[metric] = p95
    return {metric: Range(min(ends[metric]), point[metric], max(ends[metric])) for metric in TARGETS}


def load_config(path: Path = CONFIG) -> dict:
    config = json.loads(path.read_text(encoding="utf-8"))
    if config["status"] not in ("CANDIDATE", "PASS", "FAIL"):
        raise ValueError(f"invalid F2 v4 status {config['status']!r}")
    if config["engine"] != asdict(Engine()):
        raise ValueError("the simulator changed after F2 v4 was calibrated: run scripts/f2_v4_fit.py and test it again")
    return config


def zone(load: float) -> str:
    """Below half of the KV capacity only an older sweep on a shared GPU exists, so it has its own, wider margins."""
    return "measured" if load >= 0.49 else "light"


def predict(prompt: int, output: int, level: float, config: dict, kv_tokens: int | None = None, *,
            random_arrivals: bool = False) -> dict[str, Range]:
    """`level` is the number of clients, or requests per second with `random_arrivals`, which has no margins of its own
    yet and takes the widest ones."""
    engine = Engine(kv_tokens=kv_tokens or config["engine"]["kv_tokens"])
    margins = config["margins"]["light" if random_arrivals else zone(level * (prompt + output) / engine.kv_tokens)]
    return {metric: Range(r.lower * margins[metric][0], r.point, r.upper * margins[metric][1])
            for metric, r in (raw_random if random_arrivals else raw)(prompt, output, level, engine).items()}


def judge(estimate: Range, target: float) -> str:
    return "PASS" if estimate.upper <= target else "RISKY" if estimate.lower > target else "BORDERLINE"


def overall(verdicts) -> str:
    return next(v for v in ("RISKY", "BORDERLINE", "PASS") if v in verdicts)


def supported(prompt: int, output: int, level: float, engine: dict, random_arrivals: bool = False) -> str | None:
    """Why this load is outside what was measured, or None."""
    if not (PROMPT[0] <= prompt <= PROMPT[1] and OUTPUT[0] <= output <= OUTPUT[1]):
        return f"prompt {prompt} / output {output} is outside the measured {PROMPT[0]}-{PROMPT[1]} / {OUTPUT[0]}-{OUTPUT[1]} tokens"
    if random_arrivals:
        return "the arrival rate is above the supported range" if level > MAX_RATE else None
    if level > engine["max_num_seqs"] or level * (prompt + output) / engine["kv_tokens"] > MAX_LOAD:
        return "concurrency is above the measured range"
    return None


def not_gpu_tested(load: float, targets, random_arrivals: bool) -> str | None:
    """Why no DGX test backs a PASS here, or None. J8 tested both targets with random arrivals. J7 tested fixed clients,
    but only TTFT and only from half of the KV capacity up (docs/evidence/j7_j8_results.md)."""
    if random_arrivals:
        return None
    if zone(load) == "light":
        return "fixed clients below half of the KV capacity"
    return "inter-token latency with fixed clients" if "itl" in targets else None


def highest_safe(prompt: int, output: int, targets: dict[str, float], config: dict, below: float,
                 random_arrivals: bool = False) -> float:
    """Largest tested load under `below` with every tested lower load safe too. 0 if none is."""
    safe, level = 0, 0.1 if random_arrivals else 1
    while level < below:
        estimates = predict(prompt, output, level, config, random_arrivals=random_arrivals)
        if any(judge(estimates[m], t) != "PASS" for m, t in targets.items()):
            break
        safe, level = level, round(level * 1.15, 3) if random_arrivals else max(level + 1, round(level * 1.15))
    return safe


def evaluate(change, *, mechanism, slo_path, gate_path, audit, config_path=CONFIG):
    """Same contract as `f2_preflight.evaluate`: one change in, one audited verdict out."""
    verdict, reason, checks, safe, status, digest = "UNKNOWN", "", {}, None, None, None
    try:
        prompt, output = change["shape"]
        if ("concurrency" in change) == ("rate_per_s" in change):
            raise ValueError("give either concurrency or rate_per_s")
        random_arrivals = "rate_per_s" in change
        level = change["rate_per_s" if random_arrivals else "concurrency"]
        if any(type(n) is not int or n <= 0 for n in (prompt, output)):
            raise ValueError("shape must contain positive integers")
        if not (random_arrivals and type(level) is float or type(level) is int) or not isfinite(level) or level <= 0:
            raise ValueError("concurrency must be a positive integer, rate_per_s a positive number")
        digest = sha256(config_path.read_bytes()).hexdigest()
        config = load_config(config_path)
        status = config["status"]
        check = run_preflight(slo_path=slo_path, gate_state_path=gate_path, expected_mechanism=mechanism,
                              live_config=change["serving"], in_distribution=False)
        if not check.ok:
            verdict, reason = "BLOCK", "; ".join(check.errors)
        elif change["serving"]["max_num_batched_tokens"] != config["engine"]["batch_tokens"]:
            verdict, reason = "BLOCK", "batch token limit differs from the simulated server"
        elif status == "FAIL":
            verdict, reason = "BLOCK", "F2 v4 failed its GPU test"
        else:
            slo = check.slo_targets[change["group"]]
            targets = {metric: slo[name] for metric, name in TARGETS.items() if name in slo}
            if "ttft" not in targets or any(not isfinite(t) or t <= 0 for t in targets.values()):
                raise ValueError("invalid SLO targets")
            reason = supported(prompt, output, level, config["engine"], random_arrivals)
            if not reason:
                estimates = predict(prompt, output, level, config, random_arrivals=random_arrivals)
                checks = {m: {"target_s": t, **asdict(estimates[m]), "verdict": judge(estimates[m], t)}
                          for m, t in targets.items()}
                verdict = overall([c["verdict"] for c in checks.values()])
                if verdict == "PASS":
                    reason = "the upper estimates meet every target"
                    untested = not_gpu_tested(level * (prompt + output) / config["engine"]["kv_tokens"], targets, random_arrivals)
                    if status != "PASS":
                        verdict, reason = "UNKNOWN", "looks safe, but F2 v4 has not passed its GPU test yet"
                    elif untested:
                        verdict, reason = "UNKNOWN", f"looks safe, but no GPU test covers {untested}: give rate_per_s instead"
                else:
                    failing = [m.upper() for m, c in checks.items() if c["verdict"] == verdict]
                    reason = (f"even the lower estimate of {' and '.join(failing)} misses the target" if verdict == "RISKY"
                              else f"{' and '.join(failing)} is too close to the target to call: measure first")
                    safe = highest_safe(prompt, output, targets, config, level, random_arrivals)
                    unit = "rate" if random_arrivals else "concurrency"
                    reason += f" (highest safe {unit} found: {safe})" if safe else f" (no lower {unit} is safe)"
    except (OSError, KeyError, TypeError, ValueError, ArithmeticError) as exc:
        reason = f"preflight input or model unavailable: {exc}"
    ttft = checks.get("ttft", {})
    result = {"schema_version": "1", "rule": "f2-v4", "verdict": verdict, "reason": reason,
              "mechanism_id": mechanism.mechanism_id, "f2_v4_status": status, "f2_v4_config_sha256": digest,
              "inputs": change, "checks": checks, "highest_safe_load": safe,
              "prediction": {"ttft_p95_s": ttft.get("point"), "ttft_upper_s": ttft.get("upper")}}
    audit.record_verdict(mechanism.mechanism_id, "f2-preflight-v4", result)
    return result
