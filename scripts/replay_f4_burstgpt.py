from __future__ import annotations
import csv, math, pprint, yaml
from twin.f4_trend import burstgpt_rows_to_series, evaluate_fit_split_per_group

def main() -> None:
    cfg = yaml.safe_load(open("configs/burstgpt_split.yaml", encoding="utf-8"))
    f_lo, f_hi = cfg["fit"]
    fail_v = cfg["exclude_from_load"]["response_tokens_equals"]
    tok_hi = cfg["exclude_from_load"]["total_tokens_gt"]
    g_fmt = cfg["group"]
    kept_rows = []
    with open("data/BurstGPT_1.csv", encoding="utf-8", errors="replace") as fh:
        for r in csv.DictReader(fh):
            if not r.get("Timestamp"):
                continue
            ts = int(r["Timestamp"])
            re = int(float(r.get("Response tokens") or 0))
            to = int(float(r.get("Total tokens") or 0))
            if re == fail_v or to > tok_hi or not (f_lo <= ts < f_hi):
                continue
            kept_rows.append({
                "timestamp": ts,
                "group": g_fmt.format(Model=r.get("Model", ""), **{"Log Type": r.get("Log Type", "")}),
                "request_tokens": int(float(r.get("Request tokens") or 0)),
                "response_tokens": re,
                "total_tokens": to,
            })
    grps = ("ChatGPT-API log", "ChatGPT-Conversation log", "GPT-4-Conversation log")
    ser = burstgpt_rows_to_series(kept_rows, window_s=10.0, groups=grps)
    tgts = {g: sorted(w.ttft_p95_s for w in ser[g])[max(0, min(len(ser[g]) - 1, int(math.ceil(0.99 * len(ser[g]))) - 1))] for g in grps}
    res = evaluate_fit_split_per_group(kept_rows, slo_targets=tgts, min_windows=6, horizon_windows=4, window_s=10.0, max_fit_end_s=float(f_hi), step=10, rolling_window=60, groups=grps)
    pprint.pprint(res)

if __name__ == "__main__":
    main()
