import argparse
import json
import math
import sys
from decimal import Decimal
from pathlib import Path
from string import Template

import yaml


HERE = Path(__file__).resolve().parent
# With a 95% objective, the 14.4x page needs 72% slow requests averaged over an hour: 43 minutes of total slowness.
# These rules are for users, not for the budget: most requests of a tenant are slow right now.
# At least 10 of them must be slow, or a handful of requests at night would wake someone.
SLOW_SHARE, SLOW_WINDOWS, SLOW_MINIMUM = 0.5, (600, 60), 10
SLOW_RULES = (("GatewayTTFTSlow", "ttft", "first-token", "page"),
              ("GatewayITLSlow", "itl", "inter-token", "ticket"))  # A ticket, because the inter-token targets are provisional.
TIERS = (("page", 14.4, 3600, 300), ("ticket", 6, 21600, 1800), ("info", 1, 259200, 21600))


def render(slos, compression):
    if not math.isfinite(compression) or compression <= 0:
        raise ValueError("compression must be finite and positive")
    template = Template((HERE / "rules/slo_burn.yml.tmpl").read_text())
    rules = []
    for severity, burn, long, short in TIERS:
        windows = []
        for original in (long, short):
            seconds = original / compression
            if seconds < 10:
                print(f"warning: {severity} window {seconds:g}s below two 5s scrapes", file=sys.stderr)
            windows.append(f"{max(30, math.floor(seconds))}s")
        for group, target in slos["targets"].items():
            edge = float(target["ttft_p95_s"])
            if not math.isfinite(edge) or edge <= 0:
                raise ValueError("invalid TTFT threshold")
            rule = template.substitute(selector='probe="0",group=' + json.dumps(group),
                                       edge=json.dumps(str(edge)), long=windows[0], short=windows[1],
                                       limit=Decimal(str(burn)) * Decimal("0.05"), severity=severity)
            entry = yaml.safe_load(rule)
            entry["labels"]["group"] = group
            rules.append(entry)
    long, short = (f"{max(30, math.floor(seconds / compression))}s" for seconds in SLOW_WINDOWS)
    for name, metric, what, severity in SLOW_RULES:
        for group, target in slos["targets"].items():
            limit = float(target[f"{metric}_p95_s"])
            selector, edge = 'probe="0",group=' + json.dumps(group), json.dumps(str(limit))

            def slow(window):
                return (f"1 - sum by (group) (rate(gateway_{metric}_seconds_bucket{{{selector},le={edge}}}[{window}]))"
                        f" / sum by (group) (rate(gateway_{metric}_seconds_count{{{selector}}}[{window}]))")
            rules.append({
                "alert": name,
                "expr": f"({slow(long)}) > {SLOW_SHARE}\nand\n({slow(short)}) > {SLOW_SHARE}\nand\n"
                        f"(sum by (group) (increase(gateway_{metric}_seconds_count{{{selector}}}[{long}]))"
                        f" - sum by (group) (increase(gateway_{metric}_seconds_bucket{{{selector},le={edge}}}[{long}]))) >= {SLOW_MINIMUM}",
                "labels": {"severity": severity, "group": group},
                "annotations": {"summary": f"{group}: more than half of requests miss the {limit:g} s {what} target",
                                "runbook_url": "https://github.com/Benzene071106/internship-/blob/main/docs/runbooks/GatewayTTFTBurn.md"}})
    rules.append({"alert": "Watchdog", "expr": "vector(1)", "labels": {"severity": "info"},
                  "annotations": {"runbook_url": "https://github.com/Benzene071106/internship-/blob/main/docs/runbooks/Watchdog.md"}})
    return {"groups": [{"name": "gateway-slos", "rules": rules}]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--slos", type=Path, default=HERE.parent / "configs/slos.yaml")
    parser.add_argument("--compression", type=float, required=True)
    args = parser.parse_args()
    print(yaml.safe_dump(render(yaml.safe_load(args.slos.read_text()), args.compression),
                         sort_keys=False, width=160), end="")
