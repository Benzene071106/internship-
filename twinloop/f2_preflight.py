"""Evaluate one proposed load change against the reviewed F1 recipe."""
import argparse
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path

from twinloop.audit import SQLiteAuditStore
from twinloop.mechanism import Mechanism
from twinloop.preflight import DEFAULT_GATE_STATE_PATH, run_preflight


THROUGHPUT_SOURCE = "F1 per-shape throughput curve (separate from the locked TTFT recipe)"


@dataclass(frozen=True)
class Prediction:
    in_distribution: bool
    c_over_kv: float | None = None
    ttft_p95_s: float | None = None
    ttft_upper_s: float | None = None
    throughput_tok_s: float | None = None


def load_predictor(lock):
    from twin import f1_curves, f1_nested, f1_validation

    if (lock["historical_source"] != f1_validation.PUBLISHED or lock["selected"]["name"] != "chunk-log-queue"
            or lock["procedure"] != "nested-prefill-queue-v1"):
        raise ValueError("unsupported F1 lock")
    points, exclusions, _ = f1_validation.screen(f1_validation.load_sweep())
    f1_nested.verify_published_cohort(points, exclusions)
    trial, config = lock["selected"], lock["fixed_parameters"]
    predict_ttft = f1_nested.fit_candidate(points, trial, config)
    upper_factor = f1_nested.score_inner(points, trial, config).band[1]

    def predict(shape, concurrency):
        rows = [row for row in points if (row.prompt, row.output) == shape]
        if not rows:
            return Prediction(False)
        start, end = min(row.c for row in rows), max(row.c for row in rows)
        workload = replace(rows[0], c=concurrency)
        if workload.load > 1 or not start <= concurrency <= end:
            return Prediction(False, workload.load)
        measured = [{"concurrency": str(row.c), "kv_capacity_seqs": str(row.cap), "valid": "True",
                     "beyond_kv_capacity": str(row.load > 1), "out_tok_per_s_server": str(row.tput),
                     "ttft_p95_s_client": str(row.ttft)} for row in rows]
        curve = f1_curves.fit_shape_rows(measured, workload.shape)
        throughput = f1_curves.predict_rows(curve, [{"concurrency": str(concurrency),
                                                     "kv_capacity_seqs": str(workload.cap)}])[0]["pred_out_tok_per_s"]
        ttft = predict_ttft(workload)
        return Prediction(True, workload.load, ttft, ttft * max(1, upper_factor), throughput)

    return predict


def evaluate(change, *, mechanism, slo_path, gate_path, lock_path, audit, model_loader=load_predictor):
    lock_hash = None
    try:
        raw = lock_path.read_bytes()
    except OSError:
        raw = None
    if raw is not None:
        lock_hash = sha256(raw).hexdigest()
    prediction = Prediction(False)
    check = None
    verdict = "UNKNOWN"
    try:
        shape = tuple(change["shape"])
        concurrency = change["concurrency"]
        if len(shape) != 2 or any(type(n) is not int or n <= 0 for n in (*shape, concurrency)):
            raise ValueError("shape and concurrency must contain positive integers")
        check = run_preflight(slo_path=slo_path, gate_state_path=gate_path, expected_mechanism=mechanism,
                              live_config=change["serving"], in_distribution=False)
        if not check.ok:
            verdict, reason = "BLOCK", "; ".join(check.errors)
        elif check.gate_state == "FAIL":
            verdict, reason = "BLOCK", "F1 validation gate is FAIL"
        else:
            target = check.slo_targets[change["group"]]["ttft_p95_s"]
            if not isfinite(target) or target <= 0:
                raise ValueError("invalid TTFT SLO")
            if raw is None:
                raise ValueError("reviewed F1 deployment lock is unavailable")
            locked = json.loads(raw)
            if change["serving"]["max_num_batched_tokens"] != locked["fixed_parameters"]["batch_token_limit"]:
                verdict, reason = "BLOCK", "batch token limit differs from the F1 lock"
            else:
                prediction = model_loader(locked)(shape, concurrency)
                values = asdict(prediction)
                if any(v is not None and (not isfinite(v) or v <= 0) for k, v in values.items()
                       if k != "in_distribution"):
                    prediction = Prediction(False)
                    raise ValueError("nonpositive or nonfinite F1 prediction")
                if prediction.c_over_kv is not None and prediction.c_over_kv > 1:
                    verdict, reason = "RISKY", "proposed concurrency exceeds the KV capacity"
                elif not prediction.in_distribution:
                    reason = "shape or concurrency is outside the training region"
                elif None in (prediction.ttft_p95_s, prediction.ttft_upper_s, prediction.throughput_tok_s):
                    reason = "required F1 prediction is missing"
                elif prediction.ttft_upper_s > target:
                    verdict, reason = "RISKY", "upper TTFT prediction exceeds the group SLO"
                elif check.gate_state == "PASS":
                    verdict, reason = "PASS", "in training region and upper TTFT prediction meets the group SLO"
                else:
                    reason = "F1 has no clean approval"
    except (OSError, ImportError, KeyError, TypeError, ValueError, ArithmeticError, RuntimeError) as exc:
        reason = f"preflight input or model unavailable: {exc}"
    result = {"schema_version": "1", "verdict": verdict, "reason": reason,
              "mechanism_id": mechanism.mechanism_id, "f1_lock_sha256": lock_hash,
              "f1_gate_state": check.gate_state if check else None, "inputs": change,
              "prediction": asdict(prediction), "throughput_source": THROUGHPUT_SOURCE}
    audit.record_verdict(mechanism.mechanism_id, "f2-preflight", result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--change", type=Path, required=True)
    parser.add_argument("--mechanism", type=Path, required=True, help="reviewed F1 serving configuration JSON")
    parser.add_argument("--audit", type=Path, required=True)
    parser.add_argument("--slos", type=Path, default=Path("configs/slos.yaml"))
    parser.add_argument("--gate", type=Path, default=DEFAULT_GATE_STATE_PATH)
    parser.add_argument("--lock", type=Path, default=Path("configs/f1_deployment_lock.json"))
    args = parser.parse_args(argv)
    mechanism = Mechanism.from_config(json.loads(args.mechanism.read_text(encoding="utf-8")))
    change = json.loads(args.change.read_text(encoding="utf-8"))
    result = evaluate(change, mechanism=mechanism, slo_path=args.slos, gate_path=args.gate, lock_path=args.lock,
                      audit=SQLiteAuditStore(args.audit))
    print(json.dumps(result, indent=2, allow_nan=False))
