"""Check vLLM metric presence and dashboard coverage via Prometheus instant queries."""

import argparse
import json
from pathlib import Path
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
METRIC = re.compile(r"(?<![\w:])vllm[:_][A-Za-z0-9_:]+")
QUOTED = re.compile(r'"(?:[^"\\]|\\.)*"')


def panel_targets(dashboard):
    for panel in dashboard.get("panels", []):
        expressions = [target["expr"] for target in panel.get("targets", [])
                       if target.get("expr") and not target.get("hide")]
        if expressions and panel.get("type") != "row":
            yield panel["title"], expressions
        yield from panel_targets(panel)


def metric_names(expression):
    return set(METRIC.findall(QUOTED.sub("", expression)))


def inspect(base, dashboard, rules, fetch):
    panels = [(title, [metric_names(expr) for expr in expressions], expressions)
              for title, expressions in panel_targets(dashboard)]
    metrics = set().union(*(names for _, targets, _ in panels for names in targets))
    for path in sorted(rules.rglob("*.y*ml")):
        if not path.stem.endswith("_test"):
            metrics.update(METRIC.findall(path.read_text(encoding="utf-8")))
    present = {name: fetch(base, name) for name in sorted(metrics)}
    empty = []
    for title, targets, expressions in panels:
        # Mixed or fallback expressions can still show data when vLLM is absent.
        if all(names and not re.search(r"\bor\b", QUOTED.sub("", expr))
               and any(not present[name] for name in names)
               for names, expr in zip(targets, expressions)):
            empty.append(title)
    return present, empty


def fetch(base, metric):
    url = f"{base.rstrip('/')}/api/v1/query?{urlencode({'query': metric})}"
    try:
        with urlopen(url, timeout=10) as response:
            payload = json.load(response)
    except HTTPError as exc:
        raise ValueError(f"{metric}: HTTP {exc.code}") from None
    except (URLError, TimeoutError):
        raise ValueError(f"{metric}: Prometheus connection failed") from None
    data = payload.get("data", {})
    if (payload.get("status") != "success" or data.get("resultType") != "vector"
            or not isinstance(data.get("result"), list)):
        raise ValueError(f"{metric}: expected a successful instant-vector response")
    return bool(data["result"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base_url", help="Prometheus HTTP(S) base URL without credentials or API suffix")
    args = parser.parse_args()
    parts = urlsplit(args.base_url)
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.query or parts.fragment:
        parser.error("expected a plain HTTP(S) base URL")
    dashboard = ROOT / "monitoring/demo/dashboards/fleet.json"
    try:
        present, empty = inspect(args.base_url, json.loads(dashboard.read_text(encoding="utf-8")),
                                 ROOT / "monitoring/rules", fetch)
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    for name, exists in present.items():
        print(f"{name}: {'present' if exists else 'missing'}")
    print("Dashboard panels with no vLLM data:")
    for title in empty:
        print(f"- {title}")
    if not empty:
        print("- none")


if __name__ == "__main__":
    main()
