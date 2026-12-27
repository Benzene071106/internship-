from math import isclose

import pytest

from twinloop.f3_blame import interference


def additive(rises, solo):
    """TTFT = own solo level + sum of the listed rises from other present tenants."""
    def ttft(coalition):
        return {v: solo[v] + sum(rises.get((v, a), 0.0) for a in coalition if a != v) for v in coalition}
    return ttft


def test_two_tenants_names_the_aggressor():
    out = interference(["AIML", "CSE"], additive({("AIML", "CSE"): 1.4, ("CSE", "AIML"): 0.01},
                                                 {"AIML": 4.11, "CSE": 4.95}), {"AIML": 3.0, "CSE": 5.0})
    assert isclose(out["rise_s"]["AIML"]["CSE"], 1.4)
    assert isclose(out["rise_s"]["CSE"]["AIML"], 0.01)
    assert isclose(out["self_inflicted_s"]["AIML"], 1.11)
    assert out["self_inflicted_s"]["CSE"] == 0.0


def test_three_tenants_innocent_bystander_gets_zero():
    out = interference(["A", "B", "C"], additive({("A", "B"): 2.0}, {"A": 1.0, "B": 1.0, "C": 1.0}),
                       {"A": 3.0, "B": 3.0, "C": 3.0})
    assert isclose(out["rise_s"]["A"]["B"], 2.0)
    assert isclose(out["rise_s"]["A"]["C"], 0.0, abs_tol=1e-12)


def test_shares_add_to_total_rise_with_interaction():
    def ttft(coalition):
        both = {"B", "C"} <= coalition
        return {g: 1.0 + (3.0 if g == "A" and both else 0.0) for g in coalition}
    out = interference(["A", "B", "C"], ttft, {"A": 2.0, "B": 2.0, "C": 2.0})
    assert isclose(out["rise_s"]["A"]["B"] + out["rise_s"]["A"]["C"], 3.0)
    assert isclose(out["rise_s"]["A"]["B"], 1.5)


def test_rejects_single_group_and_nonfinite():
    with pytest.raises(ValueError):
        interference(["A"], lambda c: {"A": 1.0}, {"A": 1.0})
    with pytest.raises(ValueError):
        interference(["A", "B"], lambda c: {g: float("nan") for g in c}, {"A": 1.0, "B": 1.0})
