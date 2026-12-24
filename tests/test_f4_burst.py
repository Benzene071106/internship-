"""F4 v4 candidate: a request that cannot meet its first-token target is known when it arrives."""
import json

import numpy as np
import pytest

from forecast import burst

# 30 prompts of 4,000 tokens within a second. The server reads 16,000 tokens per second, slower than its best case.
ARRIVAL = np.arange(30) / 30
PROMPT = np.full(30, 4000.0)
RUN = (ARRIVAL, (np.arange(30) + 1) * 0.25 - ARRIVAL, PROMPT)


def test_unread_counts_what_came_earlier_and_has_no_first_token():
    arrival, ttft, prompt = np.array([0.0, 1.0, 2.0, 9.0]), np.array([1.5, np.nan, 1.0, 1.0]), np.array([10.0, 20.0, 30.0, 5.0])
    assert burst.unread(arrival, ttft, prompt).tolist() == [10, 30, 50, 25]  # the second one never got an answer


def test_the_live_version_gives_the_same_numbers():
    live, first = burst.Backlog(), ARRIVAL + RUN[1]
    got = []
    for i, at in enumerate(ARRIVAL):
        for j in range(i):
            if first[j] <= at:
                live.leave(j)
        got.append(live.arrive(i, 4000))
    assert np.allclose(got, burst.unread(*RUN) * burst.SECONDS_PER_TOKEN)


def test_a_burst_is_caught_before_anyone_has_waited():
    row = burst.judge([RUN])
    assert (row["bursts"], row["caught"], row["false_warnings"], row["right"]) == (1, 1, 0, 1.0)
    assert row["slow"] == 17 and row["hit"] == 13  # the first slow ones are missed: it assumes the best speed


def test_requests_after_the_first_visible_miss_do_not_count():
    slow = np.array([True, True, True, False, False])
    assert burst.first_wave(np.array([0, 2, 4, 200, 400]), slow, 3.0).tolist() == [True, True, False, False, True]


def test_a_warning_without_a_slow_request_is_false():
    arrival, _, prompt = RUN
    row = burst.judge([(arrival, np.full(30, 1.0), prompt)])
    assert row["caught"] == 0 and row["false_warnings"] == 1 and row["right"] == 0 and row["found"] is None


def test_j6_leaves_out_the_pause_cases_and_failed_requests_are_slow(tmp_path):
    rows = [{"tenant": "a", "arrival": 1.0, "prompt": 7, "output": 1, "ttft": None}, {"tenant": "a", "arrival": 0.0, "prompt": 9, "output": 1, "ttft": 1.0}]
    log = tmp_path / "coalitions/f3_cases.jsonl"
    log.parent.mkdir()
    (tmp_path / "manifest.json").write_text('{"status": "completed"}')
    log.write_text("".join(json.dumps({"case": case, "subset": ["a"], "repeat": 0, "rows": rows}) + "\n" for case in ("pause-5", "flood-180")))
    run, = burst.j6_runs(log)
    assert run[0].tolist() == [0, 1] and run[2].tolist() == [9, 7] and burst.judge([run])["slow"] == 1
    (tmp_path / "manifest.json").write_text('{"status": "failed"}')
    with pytest.raises(ValueError, match="nothing is scored"):
        burst.j6_runs(log)


def test_pass_marks():
    row = {"slow": 2000, "right": 0.95, "found": 0.70, "bursts": 10, "caught": 7}
    assert burst.verdict(row, 0.5) == "PASS" and burst.verdict({**row, "slow": 999}, 0.5) == "NO VERDICT"
    for worse in ({"right": 0.94}, {"right": None}, {"found": 0.69}, {"caught": 6}):
        assert burst.verdict({**row, **worse}, 0.5) == "FAIL"
    assert burst.verdict(row, 0.70) == "FAIL"  # no better than counting requests


def test_the_document_has_the_measured_numbers():
    text = (burst.evaluate.ROOT / "docs/f4_v4.md").read_text(encoding="utf-8")
    for name, runs in burst.dgx_runs().items():
        row = burst.judge(runs)
        assert f"| {name.removeprefix('flood')} | {row['hit']:,} of {row['slow']:,} | {row['hit']:,} of {row['flagged']:,} | {row['caught']} of {row['bursts']} |" in text
