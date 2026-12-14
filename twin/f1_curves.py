from __future__ import annotations

import argparse
import csv
import glob
import math
from pathlib import Path
from typing import Any

from twinpipe.measurements import excluded, excluded_path


SUSPECT_POINTS = frozenset({("p2048_o64", 256), ("p2048_o64", 384)})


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


def _clean_rows(rows: list[dict[str, str]], shape_name: str) -> list[dict[str, str]]:
    cleaned: list[dict[str, str]] = []
    for r in rows:
        prompt, output = (_to_float(r.get(key)) for key in ("prompt_len", "max_tokens"))
        actual_shape = f"p{prompt:g}_o{output:g}"
        c = _to_float(r.get("concurrency"))
        if (shape_name, c) in SUSPECT_POINTS or (actual_shape, c) in SUSPECT_POINTS:
            continue
        reason = str(r.get("invalid_reason") or "").strip().lower()
        if reason and reason != "nan":
            continue
        part = str(r.get("part") or "").strip().lower()
        if part == "heldout":
            continue
        cleaned.append(r)
    return cleaned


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

        train_fits = [fits[s] for s in sorted(shape_rows) if s != held_out]
        fold_preds = [predict_rows(tf, clean) for tf in train_fits]
        mean_t = [
            sum(fp[i]["pred_out_tok_per_s"] for fp in fold_preds) / len(fold_preds)
            for i in range(len(clean))
        ]
        mean_f = [
            sum(fp[i]["pred_ttft_p95_s"] for fp in fold_preds) / len(fold_preds)
            for i in range(len(clean))
        ]
        loso[held_out] = {
            "tput_mae": _mae(y_t, mean_t),
            "ttft_mae": _mae(y_f, mean_f),
        }

    return {"fits": fits, "per_shape": per_shape, "loso": loso}


def load_csv_rows(path: str) -> list[dict[str, str]]:
    if excluded_path(Path(path)):
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return [row for row in csv.DictReader(fh) if not excluded(row)]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input-glob", default="local_sweep/points_*.csv")
    parser.add_argument("--report-out", default="")
    args = parser.parse_args()

    paths = sorted(glob.glob(args.input_glob))
    shape_rows = {Path(p).stem.removeprefix("points_"): rows for p in paths if (rows := load_csv_rows(p))}
    if not shape_rows:
        raise FileNotFoundError(args.input_glob)
    res = evaluate_shapes(shape_rows)

    for name, m in res["per_shape"].items():
        lm = res["loso"][name]
        print(
            f"{name}: kv={res['fits'][name]['kv_capacity_seqs']:.2f} beyond={m['n_beyond']} "
            f"fit_tput={m['tput_mae']:.2f} fit_ttft={m['ttft_mae']:.2f} "
            f"loso_tput={lm['tput_mae']:.2f} loso_ttft={lm['ttft_mae']:.2f}"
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
                "- Cross-shape LOSO throughput error is large when shapes differ in throughput scale and KV capacity.",
            ]
        )
        out = Path(args.report_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
