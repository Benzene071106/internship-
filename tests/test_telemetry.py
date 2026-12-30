"""Is the data complete and right? Rows that are missing from the request log, and metrics that rules need."""
import json
from pathlib import Path
import random
import re

from prometheus_client import CollectorRegistry
import pytest
import yaml

from enginesim import Engine
from gateway.request_log import RequestLog
from test_model_lifecycle import CONFIG, traffic
from twinloop.drift import assess
from twinloop.shadow import answered, shadow
from twinloop.telemetry import doubts, hole_in, read_log

ROOT = Path(__file__).resolve().parents[1]
ROW = {"group": "A", "ts_start": 100.0, "prompt_tokens": 300, "output_tokens": 80, "ttft_s": 0.2, "e2e_s": 2.0, "status": "ok"}


def written(tmp_path, rows, name="gateway.jsonl"):
    path = tmp_path / name
    path.write_text("\n".join(row if isinstance(row, str) else json.dumps(row) for row in rows), encoding="utf-8")
    return path


def rows(*numbers, first=100.0):
    return [{**ROW, "ts_start": first + i, "seq": number} for i, number in enumerate(numbers)]


def test_a_full_disk_leaves_a_hole_that_the_twin_can_see(tmp_path):
    log = RequestLog(tmp_path / "gateway.jsonl", None, CollectorRegistry())
    log.open(100)

    class Full:
        closed = False

        def write(self, data):
            raise OSError("No space left on device")
    disk = log.file
    for i in range(10):
        log.file = Full() if 4 <= i < 7 else disk
        log.write({**ROW, "ts_start": 100.0 + i}, 100 + i)
    log.close()
    found, holes = read_log([log.path])
    assert len(found) == 7 and [hole.why for hole in holes] == ["3 rows are missing"]
    assert hole_in(holes, 104, 106) and not hole_in(holes, 90, 100) and not hole_in(holes, 110, 120)


def test_a_complete_log_has_no_holes(tmp_path):
    long = {**ROW, "ts_start": 99.0, "e2e_s": 3.5, "seq": 2}  # Began first and ended second.
    assert read_log([written(tmp_path, [*rows(1), long, *rows(3, 4, first=103)])])[1] == []


@pytest.mark.parametrize("lines, why", [
    (rows(5, 1, 2), "the Gateway was restarted"),
    ([rows(1)[0], '{"group": "A", "ts_st', *rows(3, first=102)], "1 rows are missing"),
    ([ROW, '{"group": "A", "ts_st', {**ROW, "ts_start": 101}], "1 lines are unreadable"),  # a log from before `seq`
    ([rows(1)[0], {**ROW, "e2e_s": -1, "seq": 2}, *rows(3, first=102)], "1 rows are missing"),
    ([*rows(1, 2), *rows(3, 4, first=50)], "the clock went back"),
])
def test_every_kind_of_hole(tmp_path, lines, why):
    assert [hole.why for hole in read_log([written(tmp_path, lines)])[1]] == [why]


def test_lost_rows_are_not_mistaken_for_a_slower_server(tmp_path):
    """The server is exactly as the model says. From the middle on, the disk is full most of the time."""
    served = sorted(traffic(Engine(), rate=16, bursts=60, prompt=1500, output=150), key=lambda r: r.finish)
    rng, half = random.Random(3), served[len(served) // 2].arrival
    lines = [{**ROW, "group": r.team, "ts_start": r.arrival, "prompt_tokens": r.prompt, "output_tokens": r.output, "ttft_s": r.ttft,
              "e2e_s": r.finish - r.arrival, "seq": n} for n, r in enumerate(served, 1) if r.arrival < half or rng.random() > 0.8]
    log, holes = read_log([written(tmp_path, lines)])
    options = {"window_s": 10.0, "min_requests": 10}
    assert assess(shadow(answered(log), Engine(), **options), CONFIG)["state"] == "DRIFT"  # What happened before.
    found = assess(shadow(answered(log), Engine(), holes=holes, **options), CONFIG)
    assert found["state"] == "OK" and found["outside_region"] > 0


def test_doubts_about_the_last_minutes():
    good = rows(1, 2, 3)
    assert doubts(good, [], 300) is None and doubts(good, [], 300, now=110) is None
    assert "180 s old" in doubts(good, [], 300, now=284) and "GatewayRequestLogFailing" in doubts(good, [], 300, now=284)
    assert "clocks differ" in doubts(good, [], 300, now=50)
    assert doubts([], [], 300) == "it has no requests"


def test_every_metric_that_a_rule_needs_is_watched():
    """A rule on a metric that is gone never fires. TelemetrySignalMissing has to know each of them."""
    groups = [group for name in ("availability.yml", "predictive.yml")
              for group in yaml.safe_load((ROOT / "monitoring/rules" / name).read_text(encoding="utf-8"))["groups"]]
    rules = {rule["alert"]: rule["expr"] for group in groups for rule in group["rules"]}
    watched = set(re.findall(r"(?:vllm:|node_)\w+", rules.pop("TelemetrySignalMissing")))
    used = set(re.findall(r"(?:vllm:|\bnode_)\w+", " ".join(rules.values())))
    assert used == watched, used ^ watched
    text = next(rule["expr"] for group in groups for rule in group["rules"] if rule["alert"] == "TelemetrySignalMissing")
    assert sum(map(int, re.findall(r"== (\d)\)\)", text))) == len(watched)


def test_the_service_map_shows_what_nobody_watches():
    from monitoring.service_map import discover, mermaid

    def ask(query):
        found = {"up": [({"job": "gateway", "instance": "g:1"}, 1), ({"job": "vllm", "instance": "v:1"}, 0), ({"job": "vllm", "instance": "old:1"}, 1),
                        ({"job": "prometheus", "instance": "p:1"}, 1), ({"job": "alertmanager", "instance": "a:1"}, 1)],
                 "count by (instance, replica)": [({"instance": "g:1", "replica": "v:1"}, 1), ({"instance": "g:1", "replica": "v:2"}, 1)],
                 "count by (instance, group)": [({"instance": "g:1", "group": 'x"]; click'}, 1)]}
        return next(([{"metric": m, "value": [0, str(v)]} for m, v in rows] for start, rows in found.items() if query.startswith(start)), [])
    nodes, edges, warnings = discover(ask)
    assert nodes["vllm", "v:1"] is False and nodes["vllm", "v:2"] is None
    assert (("gateway", "g:1"), ("vllm", "v:2")) in edges and (("prometheus", "p:1"), ("alertmanager", "a:1")) in edges
    assert [w.split(",")[0] for w in warnings] == ["the Gateway sends requests to v:2", "Prometheus reads vLLM on old:1", "Prometheus reads no notifier"]
    drawing = mermaid(nodes, edges)
    assert "v:1<br/>DOWN" in drawing and "v:2<br/>not watched" in drawing and 'x"]' not in drawing
