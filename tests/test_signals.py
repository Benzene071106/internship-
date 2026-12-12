import json

import pytest

from live.signals import build_signals, main, peak_load


GROUP = "ChatGPT-API log"
SLOS = {"window_s": 10, "targets": {GROUP: {"ttft_p95_s": 3, "itl_p95_s": 0.05}}}


def fixture(span):
    events = [{"type": "replay_start", "ts": 100, "details": {"part": "fit", "compression": 60}},
              {"type": "replay_stop", "ts": 100 + span}]
    entries, telemetry = [], []
    for i in range(0, span, 10):
        trace = f"fit-{i}"
        entries.append({"trace_id": trace, "group": GROUP, "sent_s": i + 1, "e2e_s": 5})
        telemetry.append({"trace_id": trace, "group": GROUP, "ts_start": 101 + i, "e2e_s": 5,
                          "probe": "0", "status": "ok", "ttft_s": 4, "itl_mean_s": 0.08})
    return events, entries, telemetry


def test_window_golden_and_null_evidence():
    events, entries, telemetry = fixture(60)
    signals = build_signals(events, entries, telemetry, SLOS,
                            gate=lambda rows, width: {"last_verdict": "UNKNOWN",
                                                     "reason": str(peak_load([(a, b) for a, b, _ in rows], width))},
                            blame=lambda rows, width: {GROUP: 1.0})
    assert signals[-1]["ts"] == 160
    assert signals[0]["alerts"] is None and signals[0]["group_kv"] == {GROUP: None}
    assert signals[-1]["alerts"] == [{"name": "GatewayTTFTBurn", "group": GROUP, "level": "page"}]
    assert signals[-1]["gate"] == {"last_verdict": "UNKNOWN", "reason": "1"}
    assert signals[-1]["blame"] == {GROUP: 1.0}
    empty = build_signals(events, entries, [], SLOS)
    assert all(all(row[key] is None for key in ("alerts", "gate", "blame", "trend")) for row in empty)


def test_forecast_cannot_see_later_windows_or_unfinished_latency():
    prefix = build_signals(*fixture(30), SLOS)
    events, entries, telemetry = fixture(60)
    telemetry[2]["e2e_s"] = 30
    telemetry[2]["ttft_s"] = 25
    short_events, _, _ = fixture(30)
    shorter = build_signals(short_events, entries, telemetry, SLOS)
    extended = build_signals(events, entries, telemetry, SLOS)
    assert shorter == extended[:3]
    assert prefix[:2] == extended[:2]
    assert all(row["source"] == "replay" for row in extended)


def test_peak_counts_carried_requests_and_nonoverlapping_boundaries():
    assert peak_load([(0, 1), (1, 4), (2, None)], 10) == 2


def test_cli_signals_feed_replay_stream(tmp_path):
    playback = pytest.importorskip("live.replay_stream")
    events, entries, telemetry = fixture(60)
    for name, data in (("events.jsonl", events), ("requests.jsonl", entries), ("gateway.jsonl", telemetry)):
        (tmp_path / name).write_text("".join(json.dumps(row) + "\n" for row in data), encoding="utf-8")
    signals = tmp_path / "signals.jsonl"
    output = tmp_path / "metrics.jsonl"
    main(["--run", str(tmp_path), "--gateway-log", str(tmp_path / "gateway.jsonl"), "--out", str(signals)])
    playback.main(["--run", str(tmp_path), "--gateway-log", str(tmp_path / "gateway.jsonl"),
                   "--signals", str(signals), "--out", str(output), "--instant"])
    rows = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 6 and rows[-1]["alerts"][0]["level"] == "page"
    assert rows[-1]["source"] == "replay"
    assert rows[-1]["trend"]["per_group"]["GPT-4-API log"] is None
