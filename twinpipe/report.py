"""Charts and a Markdown report for a pipeline run."""
from __future__ import annotations

import math
from pathlib import Path
from typing import Optional

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from .contracts import Mechanism, ScenarioResult, SweepPoint  # noqa: E402
from .validate import Validation  # noqa: E402

INK = "#1f2328"
MUTED = "#6e7781"
C1 = "#2f6feb"
C2 = "#d4790b"
GRID = "#d0d7de"


def _style(ax, title: str, xlabel: str, ylabel: str) -> None:
    ax.set_title(title, loc="left", fontsize=11, color=INK, fontweight="bold")
    ax.set_xlabel(xlabel, color=MUTED, fontsize=9)
    ax.set_ylabel(ylabel, color=MUTED, fontsize=9)
    ax.grid(True, color=GRID, linewidth=0.6)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    ax.tick_params(colors=MUTED, labelsize=8)


def plot_curves(mech: Mechanism, points: list[SweepPoint], out: Path) -> Path:
    fig, axes = plt.subplots(1, 2, figsize=(10, 3.8))
    colors = [C1, C2, "#1a7f37", "#8250df"]
    for k, sc in enumerate(mech.shapes):
        col = colors[k % len(colors)]
        pts = sorted((p for p in points if p.shape == sc.shape), key=lambda p: p.concurrency)
        for ax, metric, scale in ((axes[0], "ttft_p95_s", 1.0), (axes[1], "itl_p50_s", 1000.0)):
            cf = sc.curves[metric]
            ax.plot(cf.concurrency, [v * scale for v in cf.values], color=col, linewidth=1.8,
                    label=f"{sc.shape} ({sc.prompt_tokens:.0f} prompt tok)")
            ax.scatter([p.concurrency for p in pts], [getattr(p, metric) * scale for p in pts],
                       color=col, s=14, zorder=3)
        if sc.knee_concurrency:
            axes[0].axvline(sc.knee_concurrency, color=col, linestyle="--", linewidth=1)
            axes[0].annotate(f"knee c={sc.knee_concurrency}", (sc.knee_concurrency, axes[0].get_ylim()[1]),
                             xytext=(4, -12), textcoords="offset points", fontsize=8, color=col)
    for ax in axes:
        ax.set_xscale("log", base=2)
    _style(axes[0], "Time to first token rises sharply past the knee", "requests in flight", "TTFT p95 (s)")
    _style(axes[1], "Time between tokens grows with batch size", "requests in flight", "ITL p50 (ms)")
    axes[0].legend(fontsize=8, frameon=False)
    fig.tight_layout()
    fig.savefig(out, dpi=150)
    plt.close(fig)
    return out


def plot_scenarios(results: list[ScenarioResult], metric: str, out: Path,
                   measured: Optional[list[ScenarioResult]] = None, title: str = "") -> Path:
    groups = sorted({g.group for r in results for g in r.groups})
    fig, ax = plt.subplots(figsize=(max(6, 2.2 * len(groups)), 3.8))
    width = 0.8 / max(1, len(results))
    palette = [MUTED, C1, C2, "#1a7f37"]
    for k, res in enumerate(results):
        by = {g.group: g for g in res.groups}
        xs, ys, lo, hi = [], [], [], []
        for i, g in enumerate(groups):
            if g not in by:
                continue
            v = getattr(by[g], metric)
            if v is None or (isinstance(v, float) and math.isnan(v)):
                continue
            band = res.bands.get(g, {}).get(metric)
            xs.append(i + (k - (len(results) - 1) / 2) * width)
            ys.append(v)
            lo.append(v - band.low if band else 0)
            hi.append(band.high - v if band else 0)
        ax.bar(xs, ys, width * 0.9, color=palette[k % len(palette)], label=f"predicted: {res.policy}")
        ax.errorbar(xs, ys, yerr=[lo, hi], fmt="none", ecolor=INK, elinewidth=1, capsize=3)
        if measured:
            mres = next((m for m in measured if m.policy == res.policy), None)
            if mres:
                mby = {g.group: g for g in mres.groups}
                mx = [x for x, g in zip(xs, [g for g in groups if g in by]) if g in mby]
                my = [getattr(mby[g], metric) for g in groups if g in by and g in mby]
                ax.scatter(mx, my, marker="D", color=INK, s=28, zorder=4,
                           label="measured" if k == 0 else None)
    ax.set_xticks(range(len(groups)))
    ax.set_xticklabels(groups, fontsize=9)
    _style(ax, title or metric, "", "seconds" if metric.endswith("_s") else metric)
    ax.legend(fontsize=8, frameon=False)
    fig.tight_layout()
    fig.savefig(out, dpi=150)
    plt.close(fig)
    return out


def _fmt(v: Optional[float], unit: str = "s") -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "-"
    return f"{v:.2f}{unit}" if unit else f"{v:.2f}"


def write_report(
    out: Path,
    mech: Mechanism,
    predicted: list[ScenarioResult],
    measured: list[ScenarioResult],
    validations: list[Validation],
    images: list[str],
) -> Path:
    L: list[str] = []
    L.append("# Twin capacity pipeline report\n")
    L.append(f"Mechanism `{mech.mechanism_id}`, fitted {mech.created_at}. "
             f"Held-out curve error: **{mech.fit_error_mape:.1%}**.\n")
    if mech.labels:
        L.append("Labels: " + ", ".join(f"{k}={v}" for k, v in mech.labels.items()) + "\n")
    L.append("## Response curves\n")
    L.append("| Shape | Prompt tokens | Max tokens | Knee (in flight) | Max measured | TTFT p50 LOO error | ITL p50 LOO error |")
    L.append("| --- | --- | --- | --- | --- | --- | --- |")
    for s in mech.shapes:
        t = s.curves["ttft_p50_s"].loo_mape
        i = s.curves["itl_p50_s"].loo_mape
        L.append(f"| {s.shape} | {s.prompt_tokens:.0f} | {s.max_tokens} | {s.knee_concurrency or '-'} | "
                 f"{s.max_measured_concurrency} | {'-' if t is None else f'{t:.1%}'} | "
                 f"{'-' if i is None else f'{i:.1%}'} |")
    L.append("")
    for img in images:
        L.append(f"![{img}]({img})\n")

    L.append("## Policy predictions\n")
    L.append("Values are the central estimate; brackets are the p10-p90 band across Monte Carlo runs.\n")
    L.append("| Policy | Group | Requests | TTFT p95 | Gateway wait p95 | Last request done | SLO breach (min) |")
    L.append("| --- | --- | --- | --- | --- | --- | --- |")
    for res in predicted:
        for g in res.groups:
            b = res.bands.get(g.group, {})

            def br(m: str) -> str:
                return f" [{b[m].low:.2f}-{b[m].high:.2f}]" if m in b else ""
            L.append(f"| {res.policy} | {g.group} | {g.n} | {_fmt(g.ttft_p95_s)}{br('ttft_p95_s')} | "
                     f"{_fmt(g.gateway_wait_p95_s)}{br('gateway_wait_p95_s')} | "
                     f"{_fmt(g.finish_t_s)}{br('finish_t_s')} | {_fmt(g.slo_breach_minutes, '')} |")
    for res in predicted:
        for n in res.notes:
            L.append(f"\n> **{res.policy}:** {n}")
    L.append("")

    if validations:
        L.append("## Predicted vs measured\n")
        for v in validations:
            L.append(f"### {v.policy}\n")
            parts = []
            if v.ttft_p95_mape is not None:
                parts.append(f"TTFT p95 error **{v.ttft_p95_mape:.1%}**")
            if v.finish_mape is not None:
                parts.append(f"completion-time error **{v.finish_mape:.1%}**")
            if v.band_hit_rate is not None:
                parts.append(f"measured inside predicted band **{v.band_hit_rate:.0%}** of checks")
            L.append(", ".join(parts) + ".\n")
            L.append("| Group | Metric | Predicted | Band | Measured | Error |")
            L.append("| --- | --- | --- | --- | --- | --- |")
            for c in v.checks:
                band = "-" if c.band_low is None else f"{c.band_low:.2f}-{c.band_high:.2f}"
                err = (f"{c.abs_error:.2f} abs" if c.abs_error is not None else "-") if c.pct_error is None \
                    else f"{c.pct_error:.0%}"
                mark = "" if c.within_band is None else (" ✓" if c.within_band else " ✗")
                L.append(f"| {c.group} | {c.metric} | {_fmt(c.predicted, '')} | {band} | "
                         f"{_fmt(c.measured, '')}{mark} | {err} |")
            L.append("")
    if mech.notes:
        L.append("## Notes\n")
        L.extend(f"- {n}" for n in mech.notes)
    out.write_text("\n".join(L) + "\n")
    return out
