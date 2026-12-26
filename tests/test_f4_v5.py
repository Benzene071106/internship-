import json

import numpy as np
import pytest

from forecast import core, trouble, v5
from gateway import late
from scripts import late_learned


def watch(rule, kv, step=5.0):
    watcher = rule()
    return [bool((watcher.observe(step * i, value) or {}).get("warning")) for i, value in enumerate(kv)]


STALL = [0.30, 0.31, 0.30, 0.32, 0.31, 0.32] + [0.32] * 12


def test_without_a_stall_it_is_v3():
    rng = np.random.default_rng(1)
    for _ in range(20):
        kv = 0.01 + np.abs(np.cumsum(rng.normal(0.005, 0.04, 200)) + 0.3)
        assert watch(v5.Watcher, kv) == watch(core.Watcher, kv)


def test_the_jump_after_a_stall_is_not_a_trend():
    kv = STALL + [0.45, 0.58, 0.60, 0.59, 0.60, 0.58, 0.59, 0.60, 0.58, 0.59]
    assert any(watch(core.Watcher, kv)) and not any(watch(v5.Watcher, kv))


def test_a_full_cache_after_a_stall_still_warns_at_once():
    assert watch(v5.Watcher, STALL + [0.7, 1.0, 1.0])[-1]


def test_a_rise_that_goes_on_after_a_stall_is_seen_after_half_a_minute():
    kv = STALL + [0.34 + 0.05 * i for i in range(12)]
    first = watch(v5.Watcher, kv).index(True)
    assert 5 * (first - len(STALL)) in range(30, 50) and kv[first] < 0.95


def test_a_failed_reading_and_a_gap_are_followed_by_the_level_only():
    for lost in ([None], [float("nan")]):
        seen = watch(v5.Watcher, [0.3] * 1 + lost + [0.31, 0.5, 0.62, 0.63])
        assert not any(seen)
    watcher = v5.Watcher()
    for now, kv in ((0, 0.3), (5, 0.31), (100, 0.4), (105, 0.6), (110, 0.62)):
        assert not watcher.observe(now, kv)["warning"]
    assert any(watch(v5.Watcher, [0.3, 0.31, None, 0.99, 1.0, 1.0]))


def test_an_empty_server_is_not_a_stalled_one():
    kv = [0.0] * 10 + [0.12 * i for i in range(1, 9)]
    assert watch(v5.Watcher, kv) == watch(core.Watcher, kv) and any(watch(v5.Watcher, kv))


def test_random_episodes_save_false_warnings_after_a_stall_and_lose_nothing():
    rows = [v5.judge_episode(seed) for seed in range(1000, 1060)]
    stalls = [row for kind, row in rows if kind == "stall"]
    assert sum(row["v5"]["false"] for row in stalls) < sum(row["v3"]["false"] for row in stalls)
    assert all((row["v5"]["lead_s"] or 0) >= (row["v3"]["lead_s"] or 0) for _, row in rows)


def test_better_means_nothing_lost_and_something_saved():
    assert v5.better({"v3": (5, 3), "v5": (5, 1)})
    assert not v5.better({"v3": (5, 3), "v5": (4, 0)})
    assert not v5.better({"v3": (5, 3), "v5": (5, 3)})


def write(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def test_scores_both_rules_on_one_trouble_folder(tmp_path):
    for number in range(len(trouble.EPISODES)):
        world, folder = trouble.predict(number), tmp_path / trouble.FOLDER.format(number)
        folder.mkdir()
        write(folder / "requests.jsonl", [
            {"episode": number, "sent_s": at, "ttft_s": ttft, "prompt": prompt, "output": output, "error": None}
            for (at, prompt, output), ttft in zip(trouble.requests(number), world.ttft.tolist())])
        write(folder / "scrapes.jsonl", [{"episode": number, "t": t, "kv": kv, "running": None, "waiting": None}
                                         for t, kv in zip(world.series.t.tolist(), world.series.kv.tolist())])
    with pytest.raises(ValueError, match="not complete"):
        v5.score_trouble(tmp_path)
    (tmp_path / "result.json").write_text('{"source": "vLLM"}', encoding="utf-8")
    result = v5.score_trouble(tmp_path)
    assert (result["v3"]["false_warnings"]["stall"], result["v5"]["false_warnings"]["stall"]) == (2, 1)
    assert result["v3"]["warned_in_time"] == result["v5"]["warned_in_time"] == 6
    assert result["v5 is better"] and max(result["stuck readings without a stall"].values()) <= 3
    assert result["v6 repairs v3"] == "PASS" or result["v6"]["median_lead_s"] == result["v3"]["median_lead_s"]  # exact times
    assert v5.main(["--trouble", str(tmp_path)]) == 0


def test_scores_both_rules_in_the_worst_case(tmp_path):
    kv = STALL + [0.45, 0.58, 0.60, 0.59, 0.60, 0.58]
    (tmp_path / "events.json").write_text(json.dumps([{"kind": "stall", "start": 0, "end": 5 * len(kv)}]), encoding="utf-8")
    write(tmp_path / "kv.jsonl", [{"t": 5 * i, "kv": value} for i, value in enumerate(kv)])
    write(tmp_path / "gateway.jsonl", [{"ts_start": i, "ttft_s": 1, "e2e_s": 2, "expected_wait_s": 0.1} for i in range(30)])
    result = v5.score_worst_case(tmp_path)
    assert (result["v3"]["warnings"]["stall"], result["v5"]["warnings"]["stall"]) == ([1], [0])
    assert result["v5"]["stays quiet when calm"] == "NO VERDICT"


def test_prompt_sizes_are_learned_for_each_group():
    size = late.PromptSize()
    assert size.correct("a", 100) == 100
    size.learn("a", 100, 80)
    assert (size.correct("a", 100), size.correct("new", 100)) == (80, 80)
    for _ in range(200):
        size.learn("hindi", 100, 300)
    assert (size.correct("a", 100), size.correct("hindi", 100)) == (80, 300)
    for _ in range(200):
        size.learn("a", 100, 100)  # what a group sends can change
    assert size.correct("a", 100) == 100 and size.correct("a", 1) == 1


def test_offline_waits_are_the_ones_the_gateway_writes():
    """Without learning, the replay must give the plain sum of J6."""
    from forecast import burst
    rows = late_learned.predict("mixed sizes", 1)
    rows.sort(key=lambda row: row["ts_start"])
    sizes = [row["prompt_tokens"] for row in rows]
    arrival, ttft = (np.array([row[key] for row in rows]) for key in ("ts_start", "ttft_s"))
    np.testing.assert_allclose(late_learned.expected_waits(rows, sizes, False),
                               burst.unread(arrival, ttft, np.array(sizes, float)) * burst.SECONDS_PER_TOKEN)


def test_learning_repairs_the_flags_of_english_text():
    logs = {(kind, 1): late_learned.predict(kind, 1) for kind in ("many chats", "mixed sizes")}
    result = late_learned.score(logs)
    assert result["estimate"]["right"] < 0.95 < result["learned"]["right"]
    logs["many chats", 1].pop()
    with pytest.raises(ValueError, match="missing"):
        late_learned.score(logs)


def test_sizes_are_matched_by_rank():
    rows = [{"prompt_tokens": tokens} for tokens in (90, 20, None, 400)]
    assert late_learned.estimates(rows, [500, 25, 100, 10]) == [100, 25, 10, 500]


def test_v6_sees_the_same_trend_when_readings_come_late():
    kv = np.r_[0.2 + 0.001 * np.arange(10), 0.21 + 0.028 * np.arange(1, 27)]
    exact, late_by = 5.0 * np.arange(len(kv)), np.random.default_rng(3).uniform(0.0005, 0.01, len(kv))

    def first(rule, t):
        watcher = rule()
        return next(i for i, seen in enumerate([watcher.observe(*one)["warning"] for one in zip(t, kv)]) if seen)
    assert first(core.Watcher, exact) == first(v5.OnTime, exact) == first(v5.OnTime, exact + late_by)
    assert first(core.Watcher, exact + late_by) > first(core.Watcher, exact)  # the bug


def test_v6_has_to_warn_earlier_and_lose_nothing():
    def row(warned, false, lead):
        return {"slow rise": "PASS", "warned_in_time": warned, "false_warnings": {"stall": false},
                "episodes": [{"kind": "rise", "breach_s": 200.0, "lead_s": lead}]}
    assert v5.repaired({"v3": row(5, 1, 40), "v6": row(5, 1, 50)}) == "PASS"
    for worse in (row(4, 1, 50), row(5, 2, 50), row(5, 1, 40)):
        assert v5.repaired({"v3": row(5, 1, 40), "v6": worse}) == "FAIL"
