"""Frozen, nested LOSO comparison for supplementary F1 TTFT candidates."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import math
from pathlib import Path
from statistics import median

import numpy as np
from scipy.optimize import lsq_linear

from . import f1_validation as audit


CONFIG = audit.ROOT / "configs/f1_nested_candidate.json"
LOCK = audit.ROOT / "configs/f1_deployment_lock.json"
HISTORICAL_BASE = "018bcec"
KNEE_COMPARABLE = 0.01
TIE_TOLERANCE = 1e-12


def valid_number(value):
    return value is not None and math.isfinite(value) and value > 0


def finite_prediction(value):
    if not valid_number(value):
        raise ValueError("candidate returned a nonpositive or nonfinite prediction")
    return float(value)


def fit_linear(features, response, ridge, monotone=0):
    x = np.array(features)
    if not monotone:
        return audit.ridge_fit(x, np.array(response), ridge)
    penalty = np.diag([0] + [math.sqrt(ridge)] * (x.shape[1] - 1))
    lower = np.r_[np.full(x.shape[1] - monotone, -np.inf), np.zeros(monotone)]
    result = lsq_linear(np.vstack((x, penalty)), np.r_[response, np.zeros(x.shape[1])],
                        bounds=(lower, np.inf), method="bvls")
    if not result.success:
        raise ValueError("monotone component did not converge")
    return result.x


def shape_features(p):
    return np.r_[1, audit.workload(p)]


def chunk_work(p, batch_limit, *, running=None, extended=False):
    active = min(p.c, p.cap) if running is None else running
    load = [math.log1p(active * p.prompt / batch_limit)]
    if extended:
        load.append(math.log1p(max(0, p.c - p.cap) * p.prompt / batch_limit))
    return np.r_[shape_features(p), load]


def calibrate_queue(points, config):
    rows, rates = [], []
    for shape in audit.groups(points):
        pre = [p for p in points if p.shape == shape and p.load <= 1]
        if pre:
            levels = sorted({p.c for p in pre})[-config["service_levels"]:]
            rates.append(math.log(median(p.tput / p.output for p in pre if p.c in levels)))
            rows.append(shape_features(pre[0]))
    if not rates:
        raise ValueError("no pre-KV training service rates")
    coefficients = fit_linear(rows, rates, config["ridge"])
    waiting_fractions = [p.waiting / (p.c - p.cap) for p in points
                         if p.c > p.cap and valid_number(p.waiting)]
    lo, hi = config["queue_gain_bounds"]
    gain = min(hi, max(lo, median(waiting_fractions))) if waiting_fractions else 1.0

    def wait(p):
        service_rate = math.exp(float(shape_features(p) @ coefficients))
        return gain * max(0, p.c - p.cap) / service_rate

    return wait


def fit_prefill(points, config):
    observed = [p for p in points if valid_number(p.running) and valid_number(p.prefill)]
    if not observed:
        raise ValueError("no training prefill or running-batch measurements")
    batch_limit = config["batch_token_limit"]
    running_fraction = median(min(1, p.running / min(p.c, p.cap)) for p in observed)
    design = [chunk_work(p, batch_limit, running=p.running) for p in observed]
    coefficients = fit_linear(design, [math.log(p.prefill) for p in observed],
                              config["ridge"], monotone=1)

    def prefill(p):
        running = min(p.c, p.cap) * running_fraction
        return math.exp(float(chunk_work(p, batch_limit, running=running) @ coefficients))

    return prefill


def fit_candidate(points, trial, config):
    ridge = config["ridge"]
    target = [p.ttft if trial["target"] == "p95" else p.p50 for p in points]
    if not all(valid_number(t) for t in target):
        raise ValueError("required client p50 is unavailable in training")
    wait = calibrate_queue(points, config) if trial["queue"] else lambda _: 0.0
    if trial["kind"] == "components":
        prefill = fit_prefill(points, config)
        # Fit a nonnegative intercept and scales directly to the observed TTFT quantile.
        design = np.array([[1, prefill(p), wait(p)] for p in points])
        weights = 1 / np.array(target)
        penalty = np.diag([0, math.sqrt(ridge), math.sqrt(ridge)])
        component_fit = lsq_linear(np.vstack((design * weights[:, None], penalty)),
                                   np.r_[np.ones(len(target)), np.zeros(penalty.shape[0])],
                                   bounds=(0, np.inf), method="bvls")
        if not component_fit.success:
            raise ValueError("additive TTFT components did not converge")

        def base(p):
            return float(np.array([1, prefill(p), wait(p)]) @ component_fit.x)
    else:
        def features(p):
            return chunk_work(p, config["batch_token_limit"], extended=not trial["queue"])

        # Separate the training queue estimate from the positive prefill response.
        residual = [math.log(max(config["residual_floor_fraction"] * t, t - wait(p))) for p, t in zip(points, target)]
        coefficients = fit_linear([features(p) for p in points], residual, ridge,
                                  monotone=1 if trial["queue"] else 2)

        def base(p):
            return math.exp(float(features(p) @ coefficients)) + wait(p)

    if trial["target"] == "p95":
        return base
    tail = fit_linear([shape_features(p) for p in points],
                      [math.log(p.ttft / t) for p, t in zip(points, target)], ridge)
    floor = config["tail_factor_floor"]
    return lambda p: base(p) * max(floor, math.exp(float(shape_features(p) @ tail)))


def inner_predictions(points, fit):
    rows = []
    for shape in audit.groups(points):
        train = tuple(p for p in points if p.shape != shape)
        predict = fit(train)
        rows.extend((p, finite_prediction(predict(p))) for p in points if p.shape == shape)
    return rows


@dataclass(frozen=True)
class TrialScore:
    name: str
    loss: float
    knee: float | None
    complexity: int
    band: tuple[float, float]


def score_inner(points, trial, config):
    oof = inner_predictions(points, lambda train: fit_candidate(train, trial, config))
    eligible = [(p, pred) for p, pred in oof if p.shape != audit.DIAGNOSTIC_SHAPE]
    loss = median(audit.ape(p.ttft, pred) for p, pred in eligible)
    knee = [audit.ape(p.ttft, pred) for p, pred in eligible if audit.is_knee(p)]
    residuals = [math.log(p.ttft / pred) for p, pred in oof]
    band = tuple(float(math.exp(q)) for q in np.quantile(residuals, (0.05, 0.95)))
    return TrialScore(trial["name"], loss, median(knee) if knee else None, trial["complexity"], band)


def choose(scores):
    best = min(s.loss for s in scores)
    tied = [s for s in scores if abs(s.loss - best) <= TIE_TOLERANCE]
    if len(tied) > 1:
        return min(tied, key=lambda s: s.complexity)
    knee_preferred = [s for s in scores if s.loss <= best + KNEE_COMPARABLE
                      and s.knee is not None and s.knee <= audit.TTFT_GATE]
    return min(knee_preferred or scores, key=lambda s: (s.loss, s.complexity))


def try_inner(points, config):
    scores, failures = [], {}
    for trial in config["variants"]:
        try:
            scores.append(score_inner(points, trial, config))
        except (ArithmeticError, ValueError, np.linalg.LinAlgError) as exc:
            failures[trial["name"]] = str(exc)
    return scores, failures


def outer_evaluation(points, config):
    variants = {v["name"]: v for v in config["variants"]}
    all_rows = {v: [] for v in variants}
    failures = {v: {} for v in variants}
    nested, choices = [], {}
    for shape in audit.groups(points):
        train = tuple(p for p in points if p.shape != shape)
        holdout = [p for p in points if p.shape == shape]
        scores, failed = try_inner(train, config)
        for name, why in failed.items():
            failures[name][shape] = why
        if not scores:
            raise ValueError(f"{shape}: no comparable inner fits")
        selected = choose(scores)
        choices[shape] = selected
        for score in scores:
            name = score.name
            try:
                model = fit_candidate(train, variants[name], config)
                estimates = [(p, finite_prediction(model(p))) for p in holdout]
                lo, hi = score.band
                rows = [audit.Result(p, estimate, estimate * lo, estimate * hi)
                        for p, estimate in estimates]
            except (ArithmeticError, ValueError, np.linalg.LinAlgError) as exc:
                failures[name][shape] = str(exc)
                if name == selected.name:
                    raise ValueError(f"{shape}: inner winner failed outer prediction; no fallback allowed") from exc
                continue
            all_rows[name].extend(rows)
            if name == selected.name:
                nested.extend(rows)
    return nested, choices, all_rows, failures


def verify_published_cohort(points, excluded):
    expected = {(shape, int(level)) for shape, level in audit.SUSPECT_POINTS}
    seen = {(shape, int(level)) for shape, level, _ in excluded}
    if (len(points) != 30 or set(audit.groups(points)) != set(audit.SHAPES)
            or len(excluded) != 2 or seen != expected):
        raise ValueError("published cohort must have 30 eligible rows and exactly the two historical exclusions")
    if sum(p.shape != audit.DIAGNOSTIC_SHAPE for p in points) != 22:
        raise ValueError("the published sensitivity must retain 22 scored rows")


def load_config():
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    if config["historical_source"] != audit.PUBLISHED:
        raise ValueError("configured evidence differs from the published sweep")
    names = [v["name"] for v in config["variants"]]
    if not 1 <= config["rounds"] <= 3 or not 1 <= len(names) <= config["trial_budget"] <= 12:
        raise ValueError("F1 variant budget exceeded")
    if len(set(names)) != len(names):
        raise ValueError("each trial needs a unique name")
    return config


def deployment_lock(points, config):
    scores, failures = try_inner(points, config)
    selected = choose(scores)
    trial = next(v for v in config["variants"] if v["name"] == selected.name)
    # This lock uses the whole provisional sweep for training/inner validation only.
    # The locked model has no independent score until tested on separate clean data.
    return dict(
        procedure=config["name"], selected=trial, historical_source=audit.PUBLISHED,
        selection_loss=config["loss"], selection_tie_break=config["tie_break"],
        selection_knee_rule=config["knee_selection"],
        fixed_parameters={key: config[key] for key in (
            "batch_token_limit", "ridge", "service_levels", "queue_gain_bounds",
            "tail_factor_floor", "residual_floor_fraction")},
        eligible_for_independent_scoring="separate clean sweep only",
        inner_median_ape=round(selected.loss, 8),
        inner_knee_median_ape=round(selected.knee, 8) if selected.knee is not None else None,
        unavailable_trials=failures,
    )


def historical_grid(points, setting):
    rows = []
    for shape in audit.groups(points):
        training = tuple(p for p in points if p.shape != shape)
        model = audit.train(training, setting)
        for p in points:
            if p.shape == shape:
                prediction = finite_prediction(model(p))
                rows.append(audit.Result(p, prediction, math.nan, math.nan))
    return rows


def percent(value):
    return f"{value:.2%}" if value is not None and math.isfinite(value) else "-"


def cohort_errors(rows):
    sensitivity = [r for r in rows if r.point.shape != audit.DIAGNOSTIC_SHAPE]
    knee = audit.knee_rows(rows)
    return " | ".join(f"{percent(audit.median_error(group))} (n={len(group)})"
                      for group in (rows, sensitivity, knee))


def status(errors):
    result = audit.ttft_verdict(errors)
    return "PASS (candidate, awaiting clean-data confirmation)" if result == "PASS" else result


def make_report(points, excluded, config, lock):
    verify_published_cohort(points, excluded)
    if lock != deployment_lock(points, config):
        raise ValueError("deployment lock does not match the preregistered inner-only selection")
    nested, choices, rows, failures = outer_evaluation(points, config)
    if len(nested) != len(points):
        raise ValueError("nested procedure must score every eligible outer point")
    knee = audit.knee_rows(nested)
    overall = audit.ttft_verdict([r.error for r in nested])
    reviewed = audit.review_verdict(overall, audit.median_error(knee))
    if reviewed == "PASS":
        reviewed = "PASS (candidate, awaiting clean-data confirmation)"
    official_label = status([r.error for r in nested])
    historical = [(setting.description(), setting) for family in audit.VARIANTS
                  for setting in audit.variants(family)]
    older_count = len(historical) + 3
    locked_rows = rows[lock["selected"]["name"]]
    locked_error = percent(audit.median_error(locked_rows))
    sensitivity = [r for r in nested if r.point.shape != audit.DIAGNOSTIC_SHAPE]
    sensitivity_error = percent(audit.median_error(sensitivity))
    lines = [
        "# F1 TTFT generalization audit",
        "",
        f"**Official fixed gate (n=30): {official_label}.** "
        f"Client TTFT p95 outer LOSO median APE is **{percent(audit.median_error(nested))}** "
        f"against the unchanged **{audit.TTFT_GATE:.0%}** limit.",
        "",
        f"**Knee-aware readout: {reviewed}.** Overall median APE "
        f"**{percent(audit.median_error(nested))}**, knee median APE "
        f"**{percent(audit.median_error(knee))}**, and nominal interval coverage "
        f"**{audit.coverage(knee):.1%}** over {len(knee)} knee points.",
        "",
        f"**Locked candidate for clean confirmation:** `{lock['selected']['name']}` "
        f"under procedure `{config['name']}`. "
        "The [deployment lock](../configs/f1_deployment_lock.json) records its frozen settings. "
        "The official result evaluates fold-local selection. The deployment model was chosen "
        "by inner validation on all provisional training shapes and still needs independent evidence. "
        f"The locked family has {locked_error} pooled outer APE in the fixed-family diagnostic.",
        "",
        f"The n=22 scoring sensitivity yielded **{sensitivity_error} median APE**. "
        "Without 256:64, the median error exceeds the 30% reference.",
        "",
        f"The trial ledger contains **{older_count + len(rows)} documented variants**, including {older_count} earlier "
        f"and {len(rows)} new in {config['rounds']} round. A nested selector is a procedure and adds no variant.",
        "",
        "Selection uses only inner leave-one-training-shape-out client TTFT p95 median APE. "
        "Exact loss ties favor the simpler candidate. With no exact tie, a candidate within one "
        "percentage point of the best inner loss can take precedence if its inner knee APE "
        "is at most 30%. The diagnostic 256:64 shape remains in eligible training and outer scoring. "
        "Its inner validation errors stay outside selection, as in the prior audit. "
        "Outer outcomes are reported after selection and never choose a variant or a parameter.",
        "",
        f"Sweep source `{audit.PUBLISHED}`. Prior evaluation `{HISTORICAL_BASE}`. "
        "The historical 2048:64 rows at c=256 and c=384 are excluded from all fitting and scoring. "
        "The n=22 sensitivity only masks 256:64 at scoring, reusing the n=30 predictions. "
        "The knee definition remains 0.5 <= concurrency / KV capacity <= 2.",
        "",
        "## New variants and nested result",
        "",
        "| Variant | Outer n=30 APE | Sensitivity n=22 APE | Knee APE | Nominal knee interval coverage | Status |",
        "|---|---:|---:|---:|---:|---|",
    ]
    for name, output in [*rows.items(), (config["name"], nested)]:
        issue = failures.get(name, {})
        label = ("INCOMPLETE: " + ", ".join(f"{s}: {why}" for s, why in issue.items())
                 if issue else status([r.error for r in output]))
        selected_knee = audit.knee_rows(output)
        coverage = f"{audit.coverage(selected_knee):.1%}" if selected_knee else "-"
        lines.append(f"| {name} | {cohort_errors(output)} | {coverage} | {label} |")
    lines.extend([
        "", "## Inner selections by outer holdout", "",
        "| Held-out shape | Inner-selected variant | Inner median APE | Inner knee APE | Outer APE |",
        "|---|---|---:|---:|---:|",
    ])
    for hold, selection in choices.items():
        fold = [r for r in nested if r.point.shape == hold]
        lines.append(f"| {hold} | {selection.name} | {percent(selection.loss)} | "
                     f"{percent(selection.knee)} | {percent(audit.median_error(fold))} (n={len(fold)}) |")
    lines.extend([
        "", "## Earlier trials", "",
        "The 17 earlier fixed grid settings are listed separately. Their outer diagnostic scores "
        "do not enter the new selector. Three earlier model forms are listed below them.",
        "",
        "| Earlier setting | Outer APE | Sensitivity APE | Knee APE |",
        "|---|---:|---:|---:|",
    ])
    for name, setting in historical:
        try:
            lines.append(f"| {name} | {cohort_errors(historical_grid(points, setting))} |")
        except (ArithmeticError, ValueError, np.linalg.LinAlgError) as exc:
            lines.append(f"| {name} | Failed: {exc} | - | - |")
    diagnoses = audit.diagnose(points)
    for name, index in (("Main original piecewise curve", 2), ("Prior pre-KV shape log fit", 4)):
        valid = [(row[0], row[index]) for row in diagnoses if math.isfinite(row[index])]
        groups = (valid, [(p, e) for p, e in valid if p.shape != audit.DIAGNOSTIC_SHAPE],
                  [(p, e) for p, e in valid if audit.is_knee(p)])
        values = [f"{percent(median(e for _, e in group))} (n={len(group)})" if group else "-"
                  for group in groups]
        lines.append(f"| {name} | " + " | ".join(values) + " |")
    lines.extend([
        "| Earlier direct TTFT service-demand model | 45.65% (historical pre-KV n=25) | "
        "Unavailable | Unavailable |",
        "",
        "Earlier nested selection returned 34.60% overall, 48.65% in the n=22 sensitivity and "
        "56.91% at the knee. The rejected direct service-demand trial was documented without "
        "per-row outputs, so its sensitivity and knee scores cannot be reconstructed here.",
        "",
        "## Mechanisms and evidence limits",
        "",
        "The new variants use prompt work per 8192-token batch, monotone load terms, "
        "and optional queue delay from excess concurrency divided by training-only service rate. "
        "Measured waiting calibrates queue scale. Measured prefill and running batch calibrate "
        "the additive prefill component. The p50 variants fit a shape-dependent p95/p50 ratio. "
        "Predictions consume concurrency, token counts and the supplied KV capacity only.",
        "",
        "Knee intervals come from the 5th and 95th percentiles of log residuals on inner "
        "training-shape holdouts. Seven knee observations across three shapes leave "
        "coverage uncertain. The provisional shared-GPU sweep has already informed model "
        "design. Clean closed-loop repeats and open-loop transfer remain unverified.",
        "",
        "Regenerate the report from the repository root with the checked-in lock:",
        "",
        "    python -m twin.f1_nested --report-out docs/f1_fit_report.md",
        "",
    ])
    return "\n".join(lines), overall


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--lock-out", type=Path)
    action.add_argument("--report-out", type=Path)
    args = parser.parse_args(argv)
    config = load_config()
    points, excluded, _ = audit.screen(audit.load_sweep())
    verify_published_cohort(points, excluded)
    if args.lock_out:
        result = deployment_lock(points, config)
        args.lock_out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n",
                                 encoding="utf-8", newline="\n")
        return 0
    lock = json.loads(LOCK.read_text(encoding="utf-8"))
    output, verdict = make_report(points, excluded, config, lock)
    args.report_out.write_text(output, encoding="utf-8", newline="\n")
    print(output.splitlines()[2])
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
