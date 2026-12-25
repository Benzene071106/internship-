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

# Availability: of the requests that were served or failed with a 5xx, 99.5% must be served. A 429 is the limit working.
# GatewayServerErrors pages at 5%, which is before a 14.4x burn (7.2%), so only the slower burns need a rule.
AVAILABILITY, AVAILABILITY_TIERS, FAILED_MINIMUM = Decimal("0.995"), ((6, 21600, 1800), (1, 259200, 21600)), 10
BUDGET_WINDOW = 7 * 86400  # As long as monitoring/stack.sh keeps metrics.


def error_budgets(slos, compression):
    """How much of each tenant's error budget is left, and a ticket when failures use it up too fast."""
    def window(seconds):
        return f"{max(30, math.floor(seconds / compression))}s"

    def failed(window):
        # Either counter can be missing: nothing has failed yet, or nothing has ever worked.
        bad = f'sum by (group) (increase(gateway_server_errors_total{{probe="0"}}[{window}]))'
        good = f'sum by (group) (increase(gateway_requests_total{{probe="0",status="ok"}}[{window}]))'
        return f"({bad} or 0 * {good})", f"({good} or 0 * {bad})"

    def ratio(window):
        bad, good = failed(window)
        return f"{bad} / ({bad} + {good})"

    allowed, week = 1 - AVAILABILITY, window(BUDGET_WINDOW)
    rules = [{"record": "gateway:error_budget_left:ratio", "expr": f"1 - ({ratio(week)}) / {allowed}",
              "labels": {"slo": "availability"}}]
    for group, target in slos["targets"].items():
        selector = 'probe="0",group=' + json.dumps(group)
        edge = json.dumps(str(float(target["ttft_p95_s"])))
        rules.append({
            "record": "gateway:error_budget_left:ratio",
            "expr": f"1 - (1 - sum by (group) (increase(gateway_ttft_seconds_bucket{{{selector},le={edge}}}[{week}]))"
                    f" / sum by (group) (increase(gateway_ttft_seconds_count{{{selector}}}[{week}]))) / 0.05",
            "labels": {"slo": "ttft", "group": group}})
    burns = []
    for burn, long, short in AVAILABILITY_TIERS:
        limit = burn * allowed
        burns.append(f"(({ratio(window(long))}) > {limit} and ({ratio(window(short))}) > {limit}"
                     f" and {failed(window(long))[0]} >= {FAILED_MINIMUM})")
    rules.append({
        "alert": "GatewayErrorsOverBudget", "expr": "\nor\n".join(burns), "labels": {"severity": "ticket"},
        "annotations": {"summary": "{{ $labels.group }}: failing requests use up the "
                                   f"{AVAILABILITY:.1%} availability target too fast",
                        "runbook_url": "https://github.com/Benzene071106/internship-/blob/main/docs/runbooks/GatewayErrorsOverBudget.md"}})
    return {"name": "error-budgets", "rules": rules}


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
    return {"groups": [{"name": "gateway-slos", "rules": rules}, error_budgets(slos, compression)]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--slos", type=Path, default=HERE.parent / "configs/slos.yaml")
    parser.add_argument("--compression", type=float, required=True)
    args = parser.parse_args()
    print(yaml.safe_dump(render(yaml.safe_load(args.slos.read_text()), args.compression),
                         sort_keys=False, width=160), end="")
