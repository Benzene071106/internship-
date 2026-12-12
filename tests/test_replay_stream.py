from io import StringIO
import json

import pytest

from live.replay_stream import emit, frames, main


def sample():
    events = [{"type": "replay_start", "ts": 100, "details": {"compression": 60, "part": "fit"}},
              {"type": "replay_stop", "ts": 115}]
    requests = [{"trace_id": "fit-0", "group": "A", "sent_s": 1},
                {"trace_id": "fit-1", "group": "A", "sent_s": 9},
                {"trace_id": "fit-2", "group": "B", "sent_s": None}]
    rows = [{"trace_id": "fit-0", "group": "A", "status": "ok", "probe": "0", "ts_start": 101,
             "e2e_s": 1, "ttft_s": 0.2, "itl_mean_s": 0.03},
            {"trace_id": "fit-1", "group": "A", "status": "ok", "probe": "0", "ts_start": 109,
             "e2e_s": 3, "ttft_s": 0.4, "itl_mean_s": 0.06}]
    return events, requests, rows


def test_playback_counts_arrivals_and_releases_latency_only_after_completion():
    events, requests, rows = sample()
    records = list(frames(events, requests, rows, [{"ts": 112, "gate": {"last_verdict": "RISKY"}}], ["B", "A"]))
    assert [offset for offset, _ in records] == [10, 15]
    first, second = [frame for _, frame in records]
    assert first["source"] == second["source"] == "replay" and first["speedup"] == 60
    assert first["window_s"] == 10 and second["window_s"] == 5
    assert first["groups"]["A"]["req_s"] == 0.2 and second["groups"]["A"]["req_s"] == 0
    assert first["groups"]["A"]["ttft_p95_ms"] == 200
    assert second["groups"]["A"]["ttft_p95_ms"] == 400
    assert second["groups"]["A"]["itl_p95_ms"] == 60
    assert second["groups"]["B"] == {"req_s": 0, "ttft_p95_ms": None, "itl_p95_ms": None, "kv_frac": None}
    assert first["gate"] is None and second["gate"] == {"last_verdict": "RISKY"}


def test_pacing_flushes_each_frame_without_slipping_the_schedule():
    records = list(frames(*sample(), (), ["A", "B"]))
    intervals = []
    output = StringIO()
    now = 100

    def wait(seconds):
        nonlocal now
        intervals.append(seconds)
        now += seconds

    emit(records, output, clock=lambda: now, wait=wait)
    assert intervals == [10, 5]
    assert [json.loads(line)["source"] for line in output.getvalue().splitlines()] == ["replay", "replay"]


def test_refuses_heldout_and_ambiguous_gateway_pairs():
    events, requests, rows = sample()
    events[0]["details"]["part"] = "heldout"
    with pytest.raises(ValueError, match="FIT replay"):
        list(frames(events, requests, rows, (), ["A", "B"]))
    events[0]["details"]["part"] = "fit"
    with pytest.raises(ValueError, match="pair uniquely"):
        list(frames(events, requests, rows + rows, (), ["A", "B"]))


def test_cpu_only_playback_cli(tmp_path):
    events, requests, rows = sample()
    for filename, data in (("events.jsonl", events), ("requests.jsonl", requests), ("gateway.jsonl", rows)):
        (tmp_path / filename).write_text("".join(json.dumps(row) + "\n" for row in data), encoding="utf-8")
    slos = tmp_path / "slos.yml"
    slos.write_text("targets:\n  A: {ttft_p95_s: 3}\n  B: {ttft_p95_s: 5}\n", encoding="utf-8")
    out = tmp_path / "live" / "metrics.jsonl"
    argv = ["--run", str(tmp_path), "--gateway-log", str(tmp_path / "gateway.jsonl"),
            "--slos", str(slos), "--out", str(out), "--instant"]
    main(argv)
    data = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert len(data) == 2 and all(row["source"] == "replay" for row in data)
    with pytest.raises(FileExistsError):
        main(argv)
