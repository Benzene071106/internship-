from itertools import combinations

from scripts import f3_interference_check as chk


def coalition_data(rise, served=1.0):
    """Additive fake measurements: TTFT = 1 s + sum of pairwise rises from tenants present."""
    results = []
    for flood in chk.FLOODS:
        for n in (1, 2, 3):
            for c in combinations(sorted(chk.TARGETS), n):
                groups = {v: {"ttft_p95_s": 1.0 + sum(rise.get((v, a), 0) for a in c if a != v),
                              "served": int(100 * served), "offered": 100} for v in c}
                for repeat in (1, 2, 3):
                    results.append({"flood": flood, "coalition": list(c), "repeat": repeat, "groups": groups})
    return {"results": results}


def test_measured_matrix_names_the_aggressor_and_rise():
    m = chk.measured(coalition_data({("AIML", "CSE"): 2.0, ("OPS", "CSE"): 1.0}), 100)
    assert chk.top(m, "AIML") == "CSE" and abs(m["rise_s"]["AIML"]["CSE"] - 2.0) < 1e-9
    assert chk.top(m, "OPS") == "CSE"


def test_low_served_fraction_is_invalid():
    data = coalition_data({("AIML", "CSE"): 2.0}, served=0.9)
    assert chk.measured(data, 100) is None
    assert chk.judge({f: None for f in chk.FLOODS}, {})[0] == "INVALID"


def test_judge_applies_the_three_conditions_and_the_factor_of_two_band():
    meas = {f: chk.measured(coalition_data({("AIML", "CSE"): 2.0, ("OPS", "CSE"): 1.0}), f) for f in chk.FLOODS}
    same = {f: chk.measured(coalition_data({("AIML", "CSE"): 3.0, ("OPS", "CSE"): 0.5}), f) for f in chk.FLOODS}
    assert chk.judge(meas, same)[0] == "PASS"
    far = {f: chk.measured(coalition_data({("AIML", "CSE"): 5.0, ("OPS", "CSE"): 0.5}), f) for f in chk.FLOODS}
    assert chk.judge(meas, far)[0] == "FAIL"
    wrong = {f: chk.measured(coalition_data({("AIML", "OPS"): 2.0, ("OPS", "AIML"): 1.0}), f) for f in chk.FLOODS}
    assert chk.judge(meas, wrong)[0] == "FAIL"
