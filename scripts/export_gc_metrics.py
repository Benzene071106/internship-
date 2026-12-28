"""Export dashboard and predictive-rule gauges from a Prometheus range API."""
import argparse
import base64
import csv
import json
import os
from pathlib import Path
import re
import sys
from time import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from audit.secrets import read_secret  # noqa: E402

FIELDS = ("metric", "labels", "timestamp", "value", "step_s", "label")


def metrics(dashboard):
    data = json.loads(dashboard.read_text(encoding="utf-8"))
    return sorted({metric for panel in data["panels"] for target in panel.get("targets", ())
                   for metric in re.findall(r"\b(?:node|nvml)_[A-Za-z0-9_]+", target.get("expr", ""))}
                  | {"vllm:kv_cache_usage_perc"})


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch(base, headers, metric, end, hours, step):
    params = urlencode(dict(query=metric, start=end - hours * 3600, end=end, step=step))
    req = Request(base.rstrip("/") + "/api/v1/query_range?" + params, headers=headers)
    try:
        with build_opener(NoRedirect()).open(req, timeout=60) as response:
            data = json.load(response)
    except HTTPError as exc:
        raise ValueError(f"{metric}: HTTP {exc.code}") from None
    except URLError:
        raise ValueError(f"{metric}: connection failed") from None
    if data.get("status") != "success" or data.get("data", {}).get("resultType") != "matrix":
        raise ValueError(f"{metric}: expected successful matrix response")
    for series in data["data"]["result"]:
        labels = {k: v for k, v in series["metric"].items() if k != "__name__"}
        encoded = json.dumps(labels, sort_keys=True, separators=(",", ":"))
        for ts, value in series["values"]:
            yield metric, encoded, ts, value, step, "MEASURED"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--hours", type=int, default=26)
    parser.add_argument("--step", type=int, default=60)
    args = parser.parse_args()
    if not 1 <= args.hours <= 26 or args.step <= 0:
        parser.error("hours must be within 1–26 and step must be positive")
    try:
        base, token = os.getenv("GC_URL", ""), read_secret("GC_READ_TOKEN")
    except ValueError as error:
        parser.error(str(error))
    url = urlsplit(base)
    if url.scheme != "https" or not url.netloc or url.username or url.query or url.fragment or not token:
        parser.error("set GC_URL to the HTTPS Prometheus base URL and GC_READ_TOKEN or GC_READ_TOKEN_FILE")
    user = os.getenv("GC_USER")
    auth = "Basic " + base64.b64encode(f"{user}:{token}".encode()).decode() if user else f"Bearer {token}"
    end = int(time()) // args.step * args.step
    try:
        rows = [row for name in metrics(ROOT / "monitoring/demo/dashboards/fleet.json")
                for row in fetch(base, {"Authorization": auth}, name, end, args.hours, args.step)]
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    with args.out.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(FIELDS)
        writer.writerows(rows)


if __name__ == "__main__":
    main()
