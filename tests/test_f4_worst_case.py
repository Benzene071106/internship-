import json

import numpy as np
import pytest

from forecast import trouble, worst_case
from forecast.burst import SECONDS_PER_TOKEN, unread
from scripts import late_probe

T0 = 1_800_000_000.0


def log(start, arrival, ttft, prompt):
    order = np.argsort(arrival, kind="stable")
    arrival, ttft, prompt = arrival[order], ttft[order], prompt[order]
    wait = unread(arrival, ttft, prompt) * SECONDS_PER_TOKEN
    return [{"ts_start": start + a, "ttft_s": f, "e2e_s": f + 1, "expected_wait_s": w} for a, f, w in zip(arrival, ttft, wait)]


def monday():
    """Calm, slow rise, stall, flood, calm again, each ten minutes apart, on the simulated server."""
    events, rows, kv = [], [], []
    for i, (kind, number) in enumerate((("calm", 8), ("slow rise", 0), ("stall", 11), ("calm", 9))):
        world, start = trouble.predict(number), T0 + 600 * i
        rows += log(start, world.arrival, world.ttft, world.prompt)
        kv += [{"t": start + t, "kv": v} for t, v in zip(world.series.t, world.series.kv)]
        events.append({"kind": kind, "start": start, "end": start + 300})
    sent = late_probe.trial("many chats", 1)
    ttft, _ = late_probe.replay(sent)
    start = T0 + 2400
    rows += log(start, *(np.array(c, float) for c in ([r[0] for r in sent], ttft, [r[1] for r in sent])))
    kv += [{"t": start + 5 * i, "kv": 0.3} for i in range(5)]
    return [*events, {"kind": "flood", "start": start, "end": start + 25}, {"kind": "crash", "start": 0, "end": 1}], rows, kv


VERDICTS = ("v3 warns before a slow rise breaks the target", "v3 stays quiet when calm", "v4 flags a flood",
            "v4 is right during a stall", "v4 stays quiet when calm, also after a crash")


def test_a_simulated_monday_passes_and_files_are_read(tmp_path, capsys):
    events, rows, kv = monday()
    (tmp_path / "events.json").write_text(json.dumps(events))
    for name, part in (("gateway", rows), ("kv", kv)):
        (tmp_path / f"{name}.jsonl").write_text("".join(json.dumps(row) + "\n" for row in part))
    worst_case.main([str(tmp_path)])
    result = json.loads(capsys.readouterr().out)
    assert [result[name] for name in VERDICTS] == ["PASS"] * 5


def test_each_failure_is_seen():
    events, rows, kv = monday()
    never = worst_case.judge(events, rows, [{**row, "kv": 0.1} for row in kv])
    assert never[VERDICTS[0]] == "FAIL" and never[VERDICTS[1]] == "PASS"
    rising = [{**row, "kv": (row["t"] - T0) / 100} if row["t"] < T0 + 100 else row for row in kv]
    assert worst_case.judge(events, rows, rising)[VERDICTS[1]] == "FAIL"
    # A count that is never given back after a crash flags everything, also when calm.
    leak = worst_case.judge(events, [{**row, "expected_wait_s": 9.0} for row in rows], kv)
    assert [leak[name] for name in VERDICTS[2:]] == ["FAIL"] * 3
    blind = worst_case.judge(events, [{**row, "expected_wait_s": 0.0} for row in rows], kv)
    assert [blind[name] for name in VERDICTS[2:]] == ["FAIL", "NO VERDICT", "PASS"]


def test_what_did_not_happen_gets_no_verdict_and_bad_input_is_refused():
    events, rows, kv = monday()
    result = worst_case.judge([], rows, kv)
    assert [result[name] for name in VERDICTS] == ["NO VERDICT"] * 5
    with pytest.raises(ValueError, match="late_warning"):
        worst_case.judge(events, [{**rows[0], "expected_wait_s": None}], kv)
    with pytest.raises(ValueError, match="refused"):
        worst_case.judge(events, [{**rows[0], "refused_late": True}], kv)
    with pytest.raises(ValueError, match="cache was read only"):
        worst_case.judge(events, rows, kv[::3])
