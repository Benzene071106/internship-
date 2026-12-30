"""The pass marks of the two-Gateway test on real vLLM (docs/ha_gpu.md). The drill itself is stress/ha_drill.py."""
from copy import deepcopy

import pytest

from stress.ha_gpu import judge

STEP = {"answers_per_second": 20.0, "clients": {"ok": 500, "capped_ok": 60}, "most_capped_at_once": 8}
GOOD = {"nothing_fails": STEP, "rolling_update": {**STEP, "exit_codes": [0, 0]},
        "gateway_killed": {**STEP, "clients": {"ok": 500, "cut_off": 34, "capped_cut_off": 4}, "seconds_until_its_slots_are_free": 14},
        "database_killed": {**STEP, "most_capped_at_once": 12},
        "database_restored_from_backup": {**STEP, "seconds_until_limits_are_shared_again": 1, "tokens_counted_before": 5, "tokens_restored": 5}}


def test_a_good_round_passes():
    assert judge(GOOD) == []


@pytest.mark.parametrize("step, change", [
    ("nothing_fails", {"most_capped_at_once": 9}), ("nothing_fails", {"most_capped_at_once": 3}),
    ("rolling_update", {"clients": {"ok": 500, "http_502": 1}}), ("gateway_killed", {"clients": {"ok": 500, "cut_off": 73}}),
    ("gateway_killed", {"seconds_until_its_slots_are_free": None}), ("database_killed", {"answers_per_second": 15.9}),
    ("database_killed", {"most_capped_at_once": 13}), ("database_restored_from_backup", {"tokens_restored": 4})])
def test_each_mark_can_fail(step, change):
    report = deepcopy(GOOD)
    report[step].update(change)
    assert len(judge(report)) == 1
