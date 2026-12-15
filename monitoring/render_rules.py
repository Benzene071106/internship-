import argparse
import json
import math
import sys
from decimal import Decimal
from pathlib import Path
from string import Template

import yaml


HERE = Path(__file__).resolve().parent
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
