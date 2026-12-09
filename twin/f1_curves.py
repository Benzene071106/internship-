from __future__ import annotations

import argparse
import csv
import glob
import math
import re
from pathlib import Path
from statistics import median
from typing import Any

import numpy as np
from scipy.optimize import nnls


def _to_float(val: Any) -> float:
    if val is None:
        return math.nan
    s = str(val).strip()
    if not s or s.lower() in {"nan", "none", "null"}:
        return math.nan
    try:
        return float(s)
    except ValueError:
        return math.nan


def _to_bool(val: Any) -> bool:
    if val is None:
        return False
    return str(val).strip().lower() in {"1", "true", "t", "yes", "y"}


# Provisional exclusion until reviewed clean repeats replace the shared-GPU sweep.
# Do not remove merely because the original CSV says valid=True.
SUSPECT_POINTS = {(2048, 64, 256), (2048, 64, 384)}


def exclusion_reason(row: dict[str, str], shape_name: str = "") -> str | None:
    if str(row.get("part") or "").strip().lower() == "heldout":
        return "heldout traffic is not fit data"
    shape = re.fullmatch(r"p(\d+)_o(\d+)", shape_name)
    p = _to_float(row.get("prompt_len", shape[1] if shape else None))
    o = _to_float(row.get("max_tokens", shape[2] if shape else None))
    c = _to_float(row.get("concurrency"))
    if (p, o, c) in SUSPECT_POINTS:
        return "suspect shared GPU point; require reviewed clean repeat"
    if "valid" in row and not _to_bool(row["valid"]):
        return "invalid measurement"
    reason = str(row.get("invalid_reason") or "").strip()
    if reason.lower() not in {"", "nan"}:
        return reason
    return None


def _clean_rows(rows: list[dict[str, str]], shape_name: str = "") -> list[dict[str, str]]:
    return [r for r in rows if exclusion_reason(r, shape_name) is None]


def _beyond_mask(rows: list[dict[str, str]], kv_cap: float) -> list[bool]:
    out: list[bool] = []
    for r in rows:
        c = _to_float(r.get("concurrency"))
        b = _to_bool(r.get("beyond_kv_capacity")) or (math.isfinite(c) and c > kv_cap)
        out.append(b)
    return out


def _sat_val(c: float, ymax: float, k: float) -> float:
    cp = max(c, 0.0)
    return (ymax * cp) / (max(k, 1e-6) + cp)


def _fit_1d(xs: list[float], ys: list[float], kind: str) -> dict[str, Any]:
    pairs = [(x, y) for x, y in zip(xs, ys) if math.isfinite(x) and math.isfinite(y)]
    if not pairs:
        return {"n": 0, "kind": kind, "params": None}
    x_clean = [p[0] for p in pairs]
    y_clean = [p[1] for p in pairs]
    if len(pairs) == 1:
        return {"n": 1, "kind": kind, "params": {"const": y_clean[0]}}

    if kind == "saturating":
        pos = [x for x in x_clean if x > 0.0]
        lo = max(0.5, min(pos) if pos else 1.0)
        hi = max(5.0, max(x_clean) * 1.5)
        y_max_obs = max(max(y_clean), 1e-3)
        y_cap = max(y_max_obs * 2.5, 1.0)
        best_err = math.inf
        best_p = (max(y_max_obs * 1.1, 1.0), max(sorted(x_clean)[len(x_clean) // 2], 1.0))

        for i in range(40):
            t = i / 39.0 if 39 > 0 else 0.0
            kc = lo * ((hi / lo) ** t)
            num = 0.0
            den = 0.0
            for x, y in pairs:
                cp = max(x, 0.0)
                basis = cp / (kc + cp)
                num += y * basis
                den += basis * basis
            ym = min(max(num / max(den, 1e-9), y_max_obs), y_cap)
            err = sum((y - _sat_val(x, ym, kc)) ** 2 for x, y in pairs) / len(pairs)
            if err < best_err:
                best_err = err
                best_p = (ym, kc)
        return {"n": len(pairs), "kind": kind, "params": {"ymax": best_p[0], "k": best_p[1]}}

    xm = sum(x_clean) / len(x_clean)
    ym = sum(y_clean) / len(y_clean)
    den = sum((x - xm) ** 2 for x in x_clean)
    slope = sum((x - xm) * (y - ym) for x, y in pairs) / den if den > 1e-12 else 0.0
    intercept = ym - slope * xm
    return {"n": len(pairs), "kind": kind, "params": {"intercept": intercept, "slope": slope}}


def _pred_1d(model: dict[str, Any], xs: list[float]) -> list[float]:
    params = model.get("params")
    if params is None:
        return [math.nan for _ in xs]
    if "const" in params:
        return [float(params["const"]) for _ in xs]
    if model["kind"] == "saturating":
        return [_sat_val(x, float(params["ymax"]), float(params["k"])) for x in xs]
    return [float(params["intercept"]) + float(params["slope"]) * x for x in xs]


def fit_shape_rows(rows: list[dict[str, str]], shape_name: str) -> dict[str, Any]:
    clean = _clean_rows(rows, shape_name)
    kv_vals = [_to_float(r.get("kv_capacity_seqs")) for r in clean]
    kv_vals = [v for v in kv_vals if math.isfinite(v)]
    if not kv_vals:
        raise ValueError(f"Missing kv_capacity_seqs for {shape_name}")
    kv_cap = kv_vals[0]
    beyond = _beyond_mask(clean, kv_cap)

    c_all = [_to_float(r.get("concurrency")) for r in clean]
    cn_all = [c / max(kv_cap, 1.0) for c in c_all]
    t_all = [_to_float(r.get("out_tok_per_s_server")) for r in clean]
    f_all = [_to_float(r.get("ttft_p95_s_client")) for r in clean]

    c_pre = [c for c, b in zip(c_all, beyond) if not b]
    cn_pre = [cn for cn, b in zip(cn_all, beyond) if not b]
    t_pre = [t for t, b in zip(t_all, beyond) if not b]
    f_pre = [f for f, b in zip(f_all, beyond) if not b]

    cn_post = [cn for cn, b in zip(cn_all, beyond) if b]
    t_post = [t for t, b in zip(t_all, beyond) if b]
    f_post = [f for f, b in zip(f_all, beyond) if b]

    return {
        "shape": shape_name,
        "kv_capacity_seqs": kv_cap,
        "n_total": len(clean),
        "n_excluded": len(rows) - len(clean),
        "exclusions": [{"concurrency": r.get("concurrency"), "reason": exclusion_reason(r, shape_name)}
                       for r in rows if exclusion_reason(r, shape_name)],
        "n_beyond": sum(1 for b in beyond if b),
        "tput_pre": _fit_1d(c_pre, t_pre, "saturating"),
        "tput_post": _fit_1d(cn_post, t_post, "linear"),
        "ttft_pre": _fit_1d(cn_pre, f_pre, "linear"),
        "ttft_post": _fit_1d(cn_post, f_post, "linear"),
    }


def predict_rows(fit: dict[str, Any], rows: list[dict[str, str]]) -> list[dict[str, float]]:
    kv_cap = float(fit["kv_capacity_seqs"])
    beyond = _beyond_mask(rows, kv_cap)
    c_all = [_to_float(r.get("concurrency")) for r in rows]
    cn_all = [c / max(kv_cap, 1.0) for c in c_all]

    pre_t = _pred_1d(fit["tput_pre"], c_all)
    pre_f = _pred_1d(fit["ttft_pre"], cn_all)
    post_t = _pred_1d(fit["tput_post"], cn_all)
    post_f = _pred_1d(fit["ttft_post"], cn_all)

    out: list[dict[str, float]] = []
    for i, b in enumerate(beyond):
        if b:
            pt = post_t[i] if math.isfinite(post_t[i]) else pre_t[i]
            pf = post_f[i] if math.isfinite(post_f[i]) else pre_f[i]
        else:
            pt = pre_t[i]
            pf = pre_f[i]
        out.append({"pred_out_tok_per_s": pt, "pred_ttft_p95_s": pf})
    return out


def _mae(y_true: list[float], y_pred: list[float]) -> float:
    errs = [abs(yt - yp) for yt, yp in zip(y_true, y_pred) if math.isfinite(yt) and math.isfinite(yp)]
    return sum(errs) / len(errs) if errs else math.nan


def _features(row: dict[str, str]) -> tuple[np.ndarray, np.ndarray, float]:
    c, p, o, kv = (_to_float(row.get(k)) for k in
                    ("concurrency", "prompt_len", "max_tokens", "kv_capacity_seqs"))
    if not all(math.isfinite(v) and v > 0 for v in (c, p, o, kv)):
        raise ValueError("positive finite concurrency, prompt_len, max_tokens and KV capacity required")
    # Work per request, including batch-dependent prefill and decode contention.
    service = np.array([p, o, c * p, c * o])
    # Positive latency model; no target-row telemetry or measured outcomes as features.
    latency = np.array([1.0, math.log(c), math.log(p), math.log(o), math.log1p(c / kv)])
    return service, latency, c * o


def fit_response_rows(shape_rows: dict[str, list[dict[str, str]]]) -> dict[str, Any]:
    """Fit a provisional cross-shape, pre-KV model on training shapes only.

    Service demand = concurrency * output_tokens / output_tokens_per_second.
    NNLS fits relative service residuals; the coefficients cannot imply negative work.
    TTFT is log-linear in workload inputs. Neither model consumes measured target telemetry.
    """
    rows = []
    for shape, raw in sorted(shape_rows.items()):
        for row in _clean_rows(raw, shape):
            kv = _to_float(row.get("kv_capacity_seqs"))
            _features(row)  # refuse malformed workload inputs, never silently impute
            if not _beyond_mask([row], kv)[0]:
                rows.append(row)
    result: dict[str, Any] = {"kind": "token_service_v1", "training_shapes": sorted(shape_rows),
                              "n": len(rows), "throughput": None, "ttft": None,
                              "scope": "pre-KV only; provisional shared-GPU data"}
    features = [_features(r) for r in rows]
    for key, field in (("throughput", "out_tok_per_s_server"), ("ttft", "ttft_p95_s_client")):
        indices = [i for i, r in enumerate(rows) if math.isfinite(_to_float(r.get(field)))
                   and _to_float(r.get(field)) > 0]
        if not indices:
            continue
        y = np.array([_to_float(rows[i][field]) for i in indices])
        if key == "throughput":
            x = np.array([features[i][0] for i in indices])
            y = np.array([features[i][2] for i in indices]) / y
            scale = x.max(axis=0)
            coefficients = nnls(x / scale / y[:, None], np.ones(len(y)))[0] / scale
        else:
            x = np.array([features[i][1] for i in indices])
            coefficients = np.linalg.lstsq(x, np.log(y), rcond=None)[0]
        if np.linalg.matrix_rank(x) < x.shape[1]:
            continue  # insufficient shape/level coverage is unknown, never a success
        result[key] = coefficients.tolist()
    return result


def predict_response_rows(fit: dict[str, Any], rows: list[dict[str, str]]) -> list[dict[str, float]]:
    output = []
    for row in rows:
        service, latency, work = _features(row)
        t, f = math.nan, math.nan
        if not _beyond_mask([row], _to_float(row.get("kv_capacity_seqs")))[0]:
            if fit["throughput"] is not None:
                demand = float(service @ fit["throughput"])
                if demand > 0:
                    t = work / demand
            if fit["ttft"] is not None:
                log_ttft = float(latency @ fit["ttft"])
                if log_ttft < 709:
                    f = math.exp(log_ttft)
        output.append({"pred_out_tok_per_s": t, "pred_ttft_p95_s": f})
    return output


def evaluate_shapes(shape_rows: dict[str, list[dict[str, str]]]) -> dict[str, Any]:
    fits = {name: fit_shape_rows(rows, name) for name, rows in sorted(shape_rows.items())}
    per_shape: dict[str, Any] = {}
    loso: dict[str, Any] = {}

    for held_out, rows in sorted(shape_rows.items()):
        clean = _clean_rows(rows, held_out)
        y_t = [_to_float(r.get("out_tok_per_s_server")) for r in clean]
        y_f = [_to_float(r.get("ttft_p95_s_client")) for r in clean]

        in_preds = predict_rows(fits[held_out], clean)
        per_shape[held_out] = {
            "tput_mae": _mae(y_t, [p["pred_out_tok_per_s"] for p in in_preds]),
            "ttft_mae": _mae(y_f, [p["pred_ttft_p95_s"] for p in in_preds]),
            "n_beyond": fits[held_out]["n_beyond"],
        }

        train_rows = {s: shape_rows[s] for s in sorted(shape_rows) if s != held_out}
        # Missing workload metadata cannot support cross-shape predictions.
        has_shape_metadata = all("prompt_len" in r and "max_tokens" in r
                                 for rr in shape_rows.values() for r in rr)
        if has_shape_metadata:
            cross_fit = fit_response_rows(train_rows)
            predictions = predict_response_rows(cross_fit, clean)
            mean_t = [p["pred_out_tok_per_s"] for p in predictions]
            mean_f = [p["pred_ttft_p95_s"] for p in predictions]
        else:
            mean_t = [math.nan] * len(clean)
            mean_f = [math.nan] * len(clean)
        pre = [i for i, r in enumerate(clean)
               if not _beyond_mask([r], _to_float(r.get("kv_capacity_seqs")))[0]]
        def quality(actual, predicted):
            errors = [abs(actual[i] - predicted[i]) / actual[i] for i in pre
                      if math.isfinite(actual[i]) and actual[i] > 0
                      and math.isfinite(predicted[i]) and predicted[i] >= 0]
            ape = median(errors) if errors else None
            status = ("FAIL" if ape is not None and ape > 0.30 else
                      "INCONCLUSIVE" if not pre or len(errors) != len(pre) else "PASS")
            return {"median_ape": ape, "limit": 0.30, "status": status,
                    "scored": len(errors), "eligible": len(pre)}
        loso[held_out] = {
            "training_shapes": sorted(train_rows),
            "scope": "pre-KV; beyond-KV predictions unavailable",
            "throughput": quality(y_t, mean_t),
            "client_ttft": quality(y_f, mean_f),
            "tput_mae": _mae(y_t, mean_t),
            "ttft_mae": _mae(y_f, mean_f),
        }

    return {"fits": fits, "per_shape": per_shape, "loso": loso}


def load_csv_rows(path: str) -> list[dict[str, str]]:
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input-glob", default="local_sweep/points_*.csv")
    parser.add_argument("--report-out", default="")
    args = parser.parse_args()

    paths = sorted(glob.glob(args.input_glob))
    if not paths:
        raise FileNotFoundError(args.input_glob)

    shape_rows = {Path(p).stem.removeprefix("points_"): load_csv_rows(p) for p in paths}
    res = evaluate_shapes(shape_rows)

    for name, m in res["per_shape"].items():
        lm = res["loso"][name]
        print(
            f"{name}: kv={res['fits'][name]['kv_capacity_seqs']:.2f} beyond={m['n_beyond']} "
            f"fit_tput={m['tput_mae']:.2f} fit_ttft={m['ttft_mae']:.2f} "
            f"loso_tput={lm['tput_mae']:.2f} loso_ttft={lm['ttft_mae']:.2f} "
            f"excluded={res['fits'][name]['n_excluded']} "
            f"tput_gate={lm['throughput']['status']} ttft_gate={lm['client_ttft']['status']}"
        )

    if args.report_out:
        lines = [
            "# F1 Curve Fit Report",
            "",
            "| Shape | KV Cap | Beyond Rows | Fit Tput MAE | Fit TTFT MAE | LOSO Tput MAE | LOSO TTFT MAE |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
        for name, m in res["per_shape"].items():
            lm = res["loso"][name]
            lines.append(
                f"| {name} | {res['fits'][name]['kv_capacity_seqs']:.2f} | {m['n_beyond']} | "
                f"{m['tput_mae']:.2f} | {m['ttft_mae']:.2f} | {lm['tput_mae']:.2f} | {lm['ttft_mae']:.2f} |"
            )
        lines.extend(
            [
                "",
                "## Where Fits Are Poor & Caveats",
                "- Provisional closed-loop sweep data; open-loop and repeat runs are pending.",
                "- Sparse or noisy samples beyond KV capacity.",
                "- Cross-shape LOSO uses token-service throughput and log-linear TTFT, pre-KV only; inspect the fixed 30% gate with python -m eval.f1_sweep_gate.",
            ]
        )
        out = Path(args.report_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
