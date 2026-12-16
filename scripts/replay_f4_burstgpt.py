from __future__ import annotations
import csv
import math
import pprint
from typing import Iterable, Mapping, Sequence
import yaml
from twin.f4_trend import burstgpt_rows_to_series, evaluate_fit_split_per_group

DEFAULT_GROUPS = (
    "ChatGPT-API log",
    "ChatGPT-Conversation log",
    "GPT-4-Conversation log",
)


def filter_burstgpt_rows(rows: Iterable[Mapping[str, str]], cfg: Mapping[str, object]) -> list[dict[str, object]]:
    f_lo, f_hi = cfg["fit"]  # type: ignore[misc]
    excl = cfg["exclude_from_load"]  # type: ignore[index]
    fail_v = excl["response_tokens_equals"]  # type: ignore[index]
    tok_hi = excl["total_tokens_gt"]  # type: ignore[index]
    g_fmt = str(cfg["group"])
    kept: list[dict[str, object]] = []
    for r in rows:
        raw_ts = r.get("Timestamp")
        if not raw_ts:
            continue
        ts = int(raw_ts)
        re = int(float(r.get("Response tokens") or 0))
        to = int(float(r.get("Total tokens") or 0))
        if re == fail_v or to > tok_hi or not (f_lo <= ts < f_hi):
            continue
        kept.append({
            "timestamp": ts,
            "group": g_fmt.format(Model=r.get("Model", ""), **{"Log Type": r.get("Log Type", "")}),
            "request_tokens": int(float(r.get("Request tokens") or 0)),
            "response_tokens": re,
            "total_tokens": to,
        })
    return kept


def compute_slo_targets(
    series: Mapping[str, Sequence[object]],
    groups: Sequence[str] = DEFAULT_GROUPS,
    quantile: float = 0.99,
) -> dict[str, float]:
    targets: dict[str, float] = {}
    for g in groups:
        vals = sorted(float(getattr(w, "ttft_p95_s")) for w in series.get(g, ()))
        if not vals:
            targets[g] = 0.0
            continue
        idx = max(0, min(len(vals) - 1, int(math.ceil(quantile * len(vals))) - 1))
        targets[g] = vals[idx]
    return targets


def main() -> None:
    with open("configs/burstgpt_split.yaml", encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)
    _, f_hi = cfg["fit"]
    with open("data/BurstGPT_1.csv", encoding="utf-8", errors="replace") as fh:
        kept_rows = filter_burstgpt_rows(csv.DictReader(fh), cfg)
    ser = burstgpt_rows_to_series(kept_rows, window_s=10.0, groups=DEFAULT_GROUPS)
    tgts = compute_slo_targets(ser, groups=DEFAULT_GROUPS, quantile=0.99)
    res = evaluate_fit_split_per_group(
        kept_rows,
        slo_targets=tgts,
        min_windows=6,
        horizon_windows=4,
        window_s=10.0,
        max_fit_end_s=float(f_hi),
        step=10,
        rolling_window=60,
        groups=DEFAULT_GROUPS,
    )
    pprint.pprint(res)


if __name__ == "__main__":
    main()
