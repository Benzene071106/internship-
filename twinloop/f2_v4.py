"""F2 v4: is a proposed load safe for its latency targets? Judged by simulating the server, not by scaling F1.

Three answers instead of two. PASS: even the upper estimate meets the target. RISKY: even the lower estimate misses it.
BORDERLINE: the target lies between the two, so the honest answer is to measure first. Both estimates come from
`enginesim` runs at the proposed load and a few percent around it, times margins that were calibrated on measured cells
(scripts/f2_v4_fit.py, docs/evidence/f2_v4_prereg.md).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from functools import lru_cache
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path

from enginesim import Engine, closed_loop, measured_window, quantile
from twinloop.preflight import run_preflight

CONFIG = Path(__file__).resolve().parents[1] / "configs" / "f2_v4.json"
DURATION = 240.0
NEARBY = (0.95, 1.0, 1.05)  # loads around the proposal: near the KV limit a few requests change the answer
UPPER_Q = 0.97  # p95 often sits on the steep tail of the opening burst, so the upper estimate reads further out
PROMPT, OUTPUT, MAX_LOAD = (256, 2048), (64, 640), 2.05  # the measured region
TARGETS = {"ttft": "ttft_p95_s", "itl": "itl_p95_s"}


@dataclass(frozen=True)
class Range:
    """Seconds: the simulated p95 and the calibrated range around it."""
    lower: float
    point: float
    upper: float


@lru_cache(maxsize=4096)
def raw(prompt: int, output: int, concurrency: int, engine: Engine) -> dict[str, Range]:
    """Simulated ranges before any margin."""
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


def predict(prompt: int, output: int, concurrency: int, config: dict, kv_tokens: int | None = None) -> dict[str, Range]:
    engine = Engine(kv_tokens=kv_tokens or config["engine"]["kv_tokens"])
    margins = config["margins"][zone(concurrency * (prompt + output) / engine.kv_tokens)]
    return {metric: Range(r.lower * margins[metric][0], r.point, r.upper * margins[metric][1])
            for metric, r in raw(prompt, output, concurrency, engine).items()}


def judge(estimate: Range, target: float) -> str:
    return "PASS" if estimate.upper <= target else "RISKY" if estimate.lower > target else "BORDERLINE"


def overall(verdicts) -> str:
    return next(v for v in ("RISKY", "BORDERLINE", "PASS") if v in verdicts)


def supported(prompt: int, output: int, concurrency: int, engine: dict) -> str | None:
    """Why this load is outside what was measured, or None."""
    if not (PROMPT[0] <= prompt <= PROMPT[1] and OUTPUT[0] <= output <= OUTPUT[1]):
        return f"prompt {prompt} / output {output} is outside the measured {PROMPT[0]}-{PROMPT[1]} / {OUTPUT[0]}-{OUTPUT[1]} tokens"
    if concurrency > engine["max_num_seqs"] or concurrency * (prompt + output) / engine["kv_tokens"] > MAX_LOAD:
        return "concurrency is above the measured range"
    return None


def highest_safe(prompt: int, output: int, targets: dict[str, float], config: dict, below: int) -> int:
    """Largest tested concurrency under `below` with every tested lower level safe too. 0 if none is."""
    levels, level = [], 1
    while level < below:
        levels.append(level)
        level = max(level + 1, round(level * 1.15))
    safe = 0
    for level in levels:
        estimates = predict(prompt, output, level, config)
        if any(judge(estimates[m], t) != "PASS" for m, t in targets.items()):
            break
        safe = level
    return safe


def evaluate(change, *, mechanism, slo_path, gate_path, audit, config_path=CONFIG):
    """Same contract as `f2_preflight.evaluate`: one change in, one audited verdict out."""
    verdict, reason, checks, safe, status, digest = "UNKNOWN", "", {}, None, None, None
    try:
        prompt, output = change["shape"]
        concurrency = change["concurrency"]
        if any(type(n) is not int or n <= 0 for n in (prompt, output, concurrency)):
            raise ValueError("shape and concurrency must contain positive integers")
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
            if reason := supported(prompt, output, concurrency, config["engine"]) or "":
                pass
            else:
                estimates = predict(prompt, output, concurrency, config)
                checks = {m: {"target_s": t, **asdict(estimates[m]), "verdict": judge(estimates[m], t)}
                          for m, t in targets.items()}
                verdict = overall([c["verdict"] for c in checks.values()])
                if verdict == "PASS":
                    reason = "the upper estimates meet every target"
                    if status != "PASS":
                        verdict, reason = "UNKNOWN", "looks safe, but F2 v4 has not passed its GPU test yet"
                else:
                    failing = [m.upper() for m, c in checks.items() if c["verdict"] == verdict]
                    reason = (f"even the lower estimate of {' and '.join(failing)} misses the target" if verdict == "RISKY"
                              else f"{' and '.join(failing)} is too close to the target to call: measure first")
                    safe = highest_safe(prompt, output, targets, config, concurrency)
                    reason += f" (highest safe concurrency found: {safe})" if safe else " (no lower concurrency is safe)"
    except (OSError, KeyError, TypeError, ValueError, ArithmeticError) as exc:
        reason = f"preflight input or model unavailable: {exc}"
    ttft = checks.get("ttft", {})
    result = {"schema_version": "1", "rule": "f2-v4", "verdict": verdict, "reason": reason,
              "mechanism_id": mechanism.mechanism_id, "f2_v4_status": status, "f2_v4_config_sha256": digest,
              "inputs": change, "checks": checks, "highest_safe_concurrency": safe,
              "prediction": {"ttft_p95_s": ttft.get("point"), "ttft_upper_s": ttft.get("upper")}}
    audit.record_verdict(mechanism.mechanism_id, "f2-preflight-v4", result)
    return result
