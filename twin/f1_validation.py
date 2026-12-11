"""Provisional F1 TTFT evaluation on pinned historical or reviewed clean sweeps."""
from __future__ import annotations

import argparse
from collections import defaultdict
import csv
from dataclasses import dataclass
from functools import lru_cache
import glob
import io
import math
from pathlib import Path
from statistics import median
import subprocess

import numpy as np
from scipy.interpolate import PchipInterpolator
from scipy.optimize import least_squares

from .f1_curves import SUSPECT_POINTS, fit_shape_rows, predict_rows


ROOT = Path(__file__).resolve().parents[1]
PUBLISHED = "13158109e3cef666a2817c5668676605a99ae36c"
SHAPES = ("p256_o64", "p256_o512", "p2048_o64", "p2048_o512")
DIAGNOSTIC_SHAPE = "p256_o64"
TTFT_GATE = 0.30
BASELINE = "isotonic-pchip"
VARIANTS = (BASELINE, "kv-isotonic-pchip", "kv-pchip-queue", "shape-log", "shape-log-queue")


@dataclass(frozen=True)
class Point:
    shape: str
    c: int
    prompt: int
    output: int
    cap: float
    ttft: float
    tput: float

    @property
    def load(self):
        return self.c / self.cap


@dataclass(frozen=True)
class Variant:
    name: str
    ridge: float = 0
    queue_scale: float = 0

    def description(self):
        details = []
        if self.ridge:
            details.append(f"ridge={self.ridge:g}")
        if self.queue_scale:
            details.append(f"queue={self.queue_scale:g}")
        return f"{self.name} ({', '.join(details)})" if details else self.name


def variants(name):
    if name == "kv-pchip-queue":
        return tuple(Variant(name, queue_scale=gain) for gain in (0.5, 1, 2))
    if name.startswith("shape-log"):
        gains = (0.5, 1, 2) if name.endswith("queue") else (0,)
        return tuple(Variant(name, ridge, gain) for ridge in (0.1, 1, 10) for gain in gains)
    return (Variant(name),)


def load_sweep(spec=None):
    raw = defaultdict(list)
    if spec is None:
        for name in SHAPES:
            path = f"results/sweep/points_{name}.csv"
            content = subprocess.check_output(
                ["git", "show", f"{PUBLISHED}:{path}"], cwd=ROOT, encoding="utf-8",
            )
            raw[name].extend(csv.DictReader(io.StringIO(content)))
    else:
        for name in sorted(glob.glob(spec)):
            path = Path(name)
            with path.open(encoding="utf-8-sig", newline="") as handle:
                raw[path.stem.removeprefix("points_")].extend(csv.DictReader(handle))
    if not raw:
        raise ValueError("no sweep CSVs found")
    return dict(raw)


def screen(raw):
    """Return qualifying points, exclusion ledger, and suspect plot points."""
    valid, excluded, suspect = [], [], []
    for shape, rows in sorted(raw.items()):
        for row in rows:
            level = row.get("concurrency")
            if str(row.get("part", "")).strip().lower() == "heldout":
                raise ValueError("held-out input prohibited")
            try:
                if (shape, float(level)) in SUSPECT_POINTS:
                    suspect.append((shape, row))
                    raise ValueError("historical shared-GPU exclusion; diagnostic plot only")
                if str(row.get("valid", "")).lower() != "true" or str(
                        row.get("invalid_reason") or "").strip().lower() not in ("", "nan"):
                    raise ValueError("invalid measurement or missing validity")
                if (row.get("load_mode") or "closed-loop").strip().lower() != "closed-loop":
                    raise ValueError("outside closed-loop calibration protocol")
                c, prompt, output = (int(row[k]) for k in ("concurrency", "prompt_len", "max_tokens"))
                cap, ttft, tput = (float(row[k]) for k in (
                    "kv_capacity_seqs", "ttft_p95_s_client", "out_tok_per_s_server"))
                if shape != f"p{prompt}_o{output}":
                    raise ValueError("filename and workload shape disagree")
                if not all(v > 0 and math.isfinite(v) for v in (c, prompt, output, cap, ttft, tput)):
                    raise ValueError("nonpositive or nonfinite workload, client TTFT or throughput")
                if str(row.get("beyond_kv_capacity", "")).lower() == "true" and c <= cap:
                    raise ValueError("beyond-KV label and measured capacity disagree")
                valid.append(Point(shape, c, prompt, output, cap, ttft, tput))
            except (TypeError, ValueError, KeyError) as exc:
                excluded.append((shape, level, str(exc)))
    missing = set(raw) - {p.shape for p in valid}
    if missing:
        raise ValueError(f"no qualifying rows for {sorted(missing)}")
    return tuple(sorted(valid, key=lambda p: (p.shape, p.c))), excluded, suspect


def groups(points):
    return tuple(sorted({p.shape for p in points}))


def ape(actual, predicted):
    return abs(predicted - actual) / actual


def ttft_verdict(errors):
    """Fixed median absolute percentage error gate. No configuration inputs."""
    if not errors or not all(math.isfinite(value) for value in errors):
        return "INCONCLUSIVE"
    return "PASS" if median(errors) <= TTFT_GATE else "FAIL"


def monotone_curve(xs, ys):
    """Weighted pool-adjacent-violators fit then monotone PCHIP with endpoint clipping."""
    by_x = defaultdict(list)
    for x, y in zip(xs, ys):
        by_x[x].append(y)
    keys = sorted(by_x)
    blocks = []
    for key in keys:
        observations = by_x[key]
        blocks.append((sum(observations), len(observations), 1))
        while len(blocks) >= 2:
            a, b = blocks[-2:]
            if a[0] / a[1] <= b[0] / b[1]:
                break
            blocks[-2:] = [(a[0]+b[0], a[1]+b[1], a[2]+b[2])]
    levels = [total / weight for total, weight, size in blocks for _ in range(size)]
    if len(keys) == 1:
        return lambda _: levels[0]
    curve = PchipInterpolator(keys, levels, extrapolate=False)
    return lambda value: float(curve(np.clip(value, keys[0], keys[-1])))


def workload(point):
    return np.array([math.log(point.prompt / 256), math.log(point.output / 64),
                     math.log(point.cap / 512)])


def shape_features(point, queue=False):
    # A linear log-load trend, with either an extra beyond-KV slope or a
    # queue term in seconds. Fixed scales avoid test-fold normalization.
    load = min(point.load, 1) if queue else point.load
    terms = [1, *workload(point), math.log1p(load * 20)]
    return np.array(terms if queue else terms + [max(0, math.log(point.load))])


def ridge_fit(x, y, alpha):
    penalty = np.diag([0] + [math.sqrt(alpha)] * (x.shape[1] - 1))
    return np.linalg.lstsq(np.vstack((x, penalty)),
                           np.append(y, np.zeros(x.shape[1])), rcond=None)[0]


def queue_predictor(points, *, shape_aware):
    # Estimate the service rate (requests/s) from the highest two available
    # pre-KV levels on each training shape. Never use a target row's throughput.
    rates, features = [], []
    for shape in groups(points):
        subset = [p for p in points if p.shape == shape and p.load <= 1]
        if subset:
            highest = sorted({p.c for p in subset})[-2:]
            subset = [p for p in subset if p.c in highest]
            rates.append(math.log(median(p.tput / p.output for p in subset)))
            features.append(np.r_[1, workload(subset[0])])
    if not rates:
        raise ValueError("queue predictor requires a training pre-KV service rate")
    if shape_aware:
        coefficients = ridge_fit(np.array(features), np.array(rates), alpha=1)
        def log_rate(point):
            return np.r_[1, workload(point)] @ coefficients
    else:
        def log_rate(point):
            return float(np.mean(rates))

    def waiting(point):
        return max(0, point.c - point.cap) / math.exp(log_rate(point))

    return waiting


@lru_cache(maxsize=1024)
def train(points, setting):
    if setting.name == BASELINE:
        curves = []
        for shape in groups(points):
            part = [p for p in points if p.shape == shape]
            curves.append(monotone_curve([p.c for p in part], [p.ttft for p in part]))
        return lambda point: float(np.mean([curve(point.c) for curve in curves]))

    queue = setting.queue_scale > 0
    if setting.name.startswith("kv-"):
        if not queue:
            curve = monotone_curve([p.load for p in points], [p.ttft for p in points])
            return lambda point: curve(point.load)
        wait = queue_predictor(points, shape_aware=False)
        # The beyond-KV observations teach the knee height after subtracting the
        # training-fold estimate of queue growth.
        curve = monotone_curve([min(p.load, 1) for p in points],
                               [max(0.01, p.ttft - setting.queue_scale * wait(p)) for p in points])
        return lambda point: curve(min(point.load, 1)) + setting.queue_scale * wait(point)

    x = np.array([shape_features(p, queue) for p in points])
    y = np.log([p.ttft for p in points])
    coefficients = ridge_fit(x, y, setting.ridge)
    if not queue:
        return lambda point: math.exp(float(shape_features(point) @ coefficients))

    wait = queue_predictor(points, shape_aware=True)
    delays = np.array([setting.queue_scale * wait(p) for p in points])
    with np.errstate(divide="ignore"):
        log_delays = np.log(delays)

    def residual(beta):
        return np.r_[np.logaddexp(x @ beta, log_delays) - y, math.sqrt(setting.ridge) * beta[1:]]

    result = least_squares(residual, coefficients)
    if not result.success:
        raise ValueError(f"{setting.name} did not converge")
    return lambda point: (math.exp(float(shape_features(point, True) @ result.x))
                          + setting.queue_scale * wait(point))


def shape_oof(points, setting):
    errors = []
    for holdout in groups(points):
        training = tuple(p for p in points if p.shape != holdout)
        predict = train(training, setting)
        errors.extend((p, predict(p)) for p in points if p.shape == holdout)
    return errors


@lru_cache(maxsize=256)
def select(points, names):
    """Select from training-shape validation only; the flagged fold is diagnostic."""
    scored = []
    for name in names:
        for setting in variants(name):
            predictions = shape_oof(points, setting)
            losses = [ape(p.ttft, pred) for p, pred in predictions if p.shape != DIAGNOSTIC_SHAPE]
            if not losses or not all(math.isfinite(e) for e in losses):
                continue
            scored.append((median(losses), setting, predictions))
    if not scored:
        raise ValueError("no reliable inner folds for model selection")
    # Python's stable min uses the declared variant/grid order for ties.
    _, setting, oof = min(scored, key=lambda trial: trial[0])
    residuals = [math.log(p.ttft / pred) for p, pred in oof]
    band = tuple(float(math.exp(q)) for q in np.quantile(residuals, (0.05, 0.95)))
    return setting, band


@dataclass(frozen=True)
class Result:
    point: Point
    estimate: float
    low: float
    high: float

    @property
    def error(self):
        return ape(self.point.ttft, self.estimate)


def evaluate(points, names, *, by_level=False):
    # Level holdouts remove every repeat at that level. Shape holdouts remove
    # the whole shape, including metadata-derived rows used in calibration.
    key = (lambda p: (p.shape, p.c)) if by_level else (lambda p: p.shape)
    result, choices = [], {}
    for held in dict.fromkeys(map(key, points)):
        training = tuple(p for p in points if key(p) != held)
        setting, (low, high) = select(training, names)
        predict = train(training, setting)
        choices[held] = setting
        for point in points:
            if key(point) == held:
                estimate = predict(point)
                result.append(Result(point, estimate, estimate * low, estimate * high))
    return result, choices


def raw_row(point):
    return dict(concurrency=str(point.c), prompt_len=str(point.prompt), max_tokens=str(point.output),
                kv_capacity_seqs=str(point.cap), ttft_p95_s_client=str(point.ttft),
                out_tok_per_s_server=str(point.tput))


def previous_features(point):
    return [1, math.log(point.c), math.log(point.prompt), math.log(point.output), math.log1p(point.load)]


def previous_predict(points):
    # Exact TTFT part of the prior review (a6027d9). It had pre-KV scope.
    eligible = [p for p in points if p.load <= 1]
    x = np.array([previous_features(p) for p in eligible])
    if np.linalg.matrix_rank(x) < x.shape[1]:
        return lambda _: math.nan
    beta = np.linalg.lstsq(x, np.log([p.ttft for p in eligible]), rcond=None)[0]
    return lambda p: math.exp(float(previous_features(p) @ beta)) if p.load <= 1 else math.nan


def diagnose(points):
    """Main's legacy fits and prior 43.16% review, with unchanged prediction semantics."""
    fits = {s: fit_shape_rows([raw_row(p) for p in points if p.shape == s], s) for s in groups(points)}
    previous = {s: previous_predict([p for p in points if p.shape != s]) for s in fits}
    previous_all = previous_predict(points)
    data = []
    for p in points:
        preds = {s: predict_rows(fit, [raw_row(p)])[0]["pred_ttft_p95_s"] for s, fit in fits.items()}
        data.append((p, ape(p.ttft, preds[p.shape]),
                     ape(p.ttft, float(np.mean([x for s, x in preds.items() if s != p.shape]))),
                     ape(p.ttft, previous_all(p)), ape(p.ttft, previous[p.shape](p))))
    return data


def summarize(rows):
    if not rows:
        return "-"
    stats = median(r.error for r in rows)
    coverage = sum(r.low <= r.point.ttft <= r.high for r in rows) / len(rows)
    width = float(np.mean([r.high - r.low for r in rows]))
    return f"{stats:.2%} / {coverage:.1%} / {width:.1f}s (n={len(rows)})"


def mean_error(rows, index):
    errors = [r[index] for r in rows if math.isfinite(r[index])]
    return fmt_error(median(errors)) if errors else "-"


def fmt_error(error):
    return f"{error:.2%}" if math.isfinite(error) else "-"


def make_report(points, excluded, source, plot_link="f1_suspect_points.svg"):
    diagnostics = diagnose(points)
    candidates = {}
    for family in VARIANTS:
        candidates[family], _ = evaluate(points, (family,))
    features_only = tuple(name for name in VARIANTS if name != BASELINE)
    selected, choices = evaluate(points, features_only)
    candidates["Nested selection"] = selected
    within, _ = evaluate(points, features_only, by_level=True)
    status = ttft_verdict([r.error for r in selected])
    typical = median(r.error for r in selected)
    knee = lambda p: 0.5 <= p.load <= 2
    shape_subset = lambda rows, shape: [r for r in rows if r.point.shape == shape]
    lines = [
        "# F1 TTFT generalization audit",
        "",
        f"**Fixed gate: {status} — {typical:.2%} pooled outer LOSO median TTFT p95 APE "
        f"against {TTFT_GATE:.0%}.**",
        "",
        f"Inputs: {source}. Client-side streaming TTFT p95 is the measured outcome. "
        "The archived inputs are a provisional closed-loop sweep on a shared GPU "
        "with eight scheduled levels per shape. This is an analysis of existing data.",
        "",
        "## 1. Diagnose the current models",
        "",
        "Main's original piecewise fits are reproduced as written. Its LOSO estimate averages the "
        "other per-shape models and uses each training shape's KV boundary in prediction. The earlier "
        "review alternative (a6027d9) fits log TTFT and accepts pre-KV rows only. Its historical "
        "43.16% pooled median came from 25 pre-KV points. The new gate also scores eligible beyond-KV "
        "points, so compare the pre-KV columns for a like-for-like regime check.",
        "",
        "The flat 4.7–5.0 s band for 256:64 at c=32–512 is in the server histogram field. Its "
        "client-stream p95 varies from 3.31 to 5.02 s there, alongside non-monotone throughput. "
        "Treat the shape as possibly contaminated or client-bound. Keep it in training and scoring "
        "under the same rules, report its results separately, and omit only its inner validation "
        "loss from hyperparameter and model selection. The cause of the anomaly remains unknown.",
        "",
        "| Shape / regime | n | Main fit APE | Main LOSO APE | Prior log fit APE | Prior log LOSO APE |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for shape in (*groups(points), "Pooled"):
        for label, beyond in (("pre-KV", False), ("beyond-KV", True)):
            subset = [r for r in diagnostics if (shape == "Pooled" or r[0].shape == shape)
                      and (r[0].load > 1) == beyond]
            if subset:
                lines.append(f"| {shape} / {label} | {len(subset)} | "
                             + " | ".join(mean_error(subset, i) for i in range(1, 5)) + " |")
    lines.extend([
        "",
        "In the historical sweep, the prior log fit has large errors at low concurrency for 2048:512, near "
        "the knee for 2048:64, and at c=16 and c=512 for 256:64. In-sample values were used for fitting.",
        "",
        "## 2. Variants and validation",
        "",
        "- **isotonic-pchip** is the System Pipeline baseline. Fit each training shape's raw concurrency "
        "with isotonic regression then monotone PCHIP, clip to observed endpoints and average curves in LOSO.",
        "- **kv-isotonic-pchip** pools by concurrency / KV capacity with the same monotone smoother.",
        "- **kv-pchip-queue** fits a monotone curve through the knee and adds an estimate of queue time "
        "from excess concurrency divided by training-only service rate.",
        "- **shape-log** fits log TTFT using concurrency / KV capacity, prompt size, output size, "
        "capacity and a beyond-KV slope.",
        "- **shape-log-queue** adds an explicit queue term in seconds to the predicted positive "
        "pre-KV response. Training beyond-KV rows contribute to the log residual fit.",
        "",
        "For each outer shape, inner leave-one-training-shape-out validation chooses the ridge penalty "
        "from 0.1, 1, 10 and queue multiplier from 0.5, 1, 2 when applicable. A fixed-family row uses "
        "that inner grid for its own family. Nested selection also chooses the family in the inner loop "
        "and is the only selection procedure judged for the final verdict. It does not select the "
        "lowest retrospective outer score. Training service rates use the median request-equivalent "
        "throughput (output tokens/s divided by output tokens/request) at the highest two available "
        "pre-KV levels of each training shape. No measured test-row throughput enters prediction.",
        "",
        "Intervals use the 5th/95th percentiles of signed log(actual/predicted) residuals from "
        "training-shape holdouts at the selected setting. Coverage is the fraction of observations "
        "inside the interval; sharpness is mean interval width in seconds. With at most three "
        "calibration shapes, these are nominal 90% intervals, without a coverage guarantee.",
        "",
        "Each cell reports median APE / interval coverage / mean width. Knee-region points have "
        "0.5 ≤ concurrency/KV ≤ 2, across both regimes. OOD means an unseen shape. The ID estimate "
        "holds out all repeats of one level but retains other levels from that shape.",
        "",
        "| Variant | Outer LOSO (OOD) | Pre-KV | Beyond KV | Knee region | 256:64 only |",
        "|---|---|---|---|---|---|",
    ])
    for name, rows in candidates.items():
        subsets = (rows, [r for r in rows if r.point.load <= 1], [r for r in rows if r.point.load > 1],
                   [r for r in rows if knee(r.point)], shape_subset(rows, DIAGNOSTIC_SHAPE))
        lines.append(f"| {name} | " + " | ".join(summarize(rows) for rows in subsets) + " |")
    lines.extend([
        "",
        f"In-distribution level holdouts (nested selection): **{summarize(within)}**. "
        f"ID knee subset: {summarize([r for r in within if knee(r.point)])}. "
        f"ID 256:64: {summarize(shape_subset(within, DIAGNOSTIC_SHAPE))}.",
        "",
        "| OOD shape | Selected by inner CV | Median APE / coverage / width | Knee region |",
        "|---|---|---|---|",
    ])
    for shape, choice in choices.items():
        rows = shape_subset(selected, shape)
        lines.append(f"| {shape} | {choice.description()} | {summarize(rows)} | "
                     f"{summarize([r for r in rows if knee(r.point)])} |")
    lines.extend([
        "",
        "## 3. Per-level diagnostic and selected predictions",
        "",
        "Prior means the earlier a6027d9 pre-KV model. Dashes mark predictions outside its scope. "
        "Main fit and prior fit are in-sample. The selected OOD estimate and interval never see the target shape.",
        "",
        "| Shape | c | Regime | c/KV | Observed TTFT s | Main fit APE | Main LOSO APE | Prior fit APE | "
        "Prior LOSO APE | Selected OOD estimate [interval] s | OOD APE | ID APE |",
        "|---|---:|---|---:|---:|---:|---:|---:|---:|---|---:|---:|",
    ])
    id_by = {id(r.point): r for r in within}
    ood_by = {id(r.point): r for r in selected}
    for point, old_fit, old_loso, prior_fit, prior_loso in diagnostics:
        res, id_result = ood_by[id(point)], id_by[id(point)]
        regime = "pre" if point.load <= 1 else "beyond"
        if knee(point):
            regime += ", knee"
        diagnostic_errors = " | ".join(map(fmt_error, (old_fit, old_loso, prior_fit, prior_loso)))
        lines.append(f"| {point.shape} | {point.c} | {regime} | {point.load:.3f} | {point.ttft:.3f} | "
                     f"{diagnostic_errors} | {res.estimate:.2f} [{res.low:.2f}, {res.high:.2f}] | "
                     f"{res.error:.2%} | {id_result.error:.2%} |")
    lines.extend(["", "## 4. Exclusions and rerun", ""])
    if excluded:
        for shape, level, reason in excluded:
            lines.append(f"- {shape} at c={level}: {reason}.")
    else:
        lines.append("- No exclusions.")
    lines.extend([
        "",
        "The two suspect 2048:64 rows are excluded from every fit, inner fold, interval calibration "
        f"and scored test. Their readings appear only in the [diagnostic plot]({plot_link}). "
        "Nonsuspect beyond-KV rows stay in the new evaluation. This branch proposes a review alternative "
        "and retains the existing per-shape fitter and its public interface. Neither result establishes "
        "production generalization or acceptance of F2/F4.",
        "",
        "Rerun the pinned published analysis from the repository root:",
        "",
        '    python -m twin.f1_validation --report-out docs/f1_fit_report.md --plot-out docs/f1_suspect_points.svg',
        "",
        "For clean reviewed closed-loop repeats, place one points_pN_oN.csv per shape in a separate "
        "folder. Preserve run IDs separately and include the original validity, capacity and client "
        "TTFT columns. Use the reviewed source hash or evidence identifier as --source-label:",
        "",
        '    python -m twin.f1_validation --input-glob "clean/points_*.csv" --source-label CLEAN_RUN_COMMIT --report-out clean/f1.md --plot-out clean/f1_suspect_points.svg',
        "",
        "The suspect shape/levels stay excluded until a reviewer clears them using clean repeats. "
        "Validate the frozen chosen method on a separate clean sweep and open-loop fit-traffic replay "
        "before proposing deployment. The clean command recalculates closed-loop LOSO and is not "
        "independent open-loop validation.",
    ])
    return "\n".join(lines) + "\n", status


def plot_suspects(points, suspect, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    matplotlib.rcParams.update({"svg.hashsalt": "f1-suspect-points", "svg.fonttype": "none"})
    shape = "p2048_o64"
    selected = [p for p in points if p.shape == shape]
    fig, axes = plt.subplots(1, 2, figsize=(9, 3.6), layout="constrained")
    for ax, name, ylabel, field in zip(axes, ("ttft", "tput"),
                                     ("Client TTFT p95 (s)", "Output throughput (tok/s)"),
                                     ("ttft_p95_s_client", "out_tok_per_s_server")):
        ax.scatter([p.c for p in selected], [getattr(p, name) for p in selected], label="Retained")
        for index, (_, row) in enumerate(suspect):
            try:
                x, y = float(row["concurrency"]), float(row[field])
            except (TypeError, ValueError, KeyError):
                continue
            ax.scatter(x, y, marker="x", color="tab:red", s=80, label="Excluded" if index == 0 else None)
        if selected:
            ax.axvline(selected[0].cap, color="0.5", linestyle="--", label="KV capacity")
            ax.legend()
        ax.set(xlabel="Closed-loop concurrency", ylabel=ylabel)
    fig.suptitle("2048:64 sweep diagnostic")
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, metadata={"Date": None})
    plt.close(fig)
    if path.suffix.lower() == ".svg":
        svg = path.read_text(encoding="utf-8")
        path.write_text("\n".join(line.rstrip() for line in svg.splitlines()) + "\n",
                        encoding="utf-8", newline="\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-glob")
    parser.add_argument("--source-label", help="evidence identifier for replacement input CSVs")
    parser.add_argument("--report-out", type=Path, required=True)
    parser.add_argument("--plot-out", type=Path)
    args = parser.parse_args(argv)
    if bool(args.input_glob) != bool(args.source_label):
        parser.error("--input-glob and --source-label must be supplied together")
    points, excluded, suspect = screen(load_sweep(args.input_glob))
    if len(groups(points)) < 4:
        parser.error("nested ID and LOSO comparison requires at least four usable shapes")
    source = args.source_label or f"published results/sweep CSVs at `{PUBLISHED}`"
    plot = args.plot_out or args.report_out.with_name("f1_suspect_points.svg")
    if plot.resolve().parent != args.report_out.resolve().parent:
        parser.error("--plot-out must be in the report directory")
    contents, verdict = make_report(points, excluded, source, plot.name)
    args.report_out.parent.mkdir(parents=True, exist_ok=True)
    args.report_out.write_text(contents, encoding="utf-8", newline="\n")
    plot_suspects(points, suspect, plot)
    verdict_line = contents.splitlines()[2].strip("*").replace(chr(0x2014), "-")
    print(verdict_line)
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
