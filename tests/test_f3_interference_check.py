from types import SimpleNamespace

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
    m = chk.measured(coalition_data({("AIML", "CSE"): 2.0, ("OPS", "CSE"): 1.0}), chk.FLOODS[0])
    assert chk.top(m, "AIML") == "CSE" and abs(m["rise_s"]["AIML"]["CSE"] - 2.0) < 1e-9
    assert chk.top(m, "OPS") == "CSE"


def test_low_served_fraction_is_invalid():
    data = coalition_data({("AIML", "CSE"): 2.0}, served=0.9)
    assert chk.measured(data, chk.FLOODS[0]) is None
    assert chk.judge({f: None for f in chk.FLOODS}, {})[0] == "INVALID"


def test_judge_applies_the_three_conditions_and_the_factor_of_two_band():
    meas = {f: chk.measured(coalition_data({("AIML", "CSE"): 2.0, ("OPS", "CSE"): 1.0}), f) for f in chk.FLOODS}
    same = {f: chk.measured(coalition_data({("AIML", "CSE"): 3.0, ("OPS", "CSE"): 0.5}), f) for f in chk.FLOODS}
    assert chk.judge(meas, same)[0] == "PASS"
    far = {f: chk.measured(coalition_data({("AIML", "CSE"): 5.0, ("OPS", "CSE"): 0.5}), f) for f in chk.FLOODS}
    assert chk.judge(meas, far)[0] == "FAIL"
    wrong = {f: chk.measured(coalition_data({("AIML", "OPS"): 2.0, ("OPS", "AIML"): 1.0}), f) for f in chk.FLOODS}
    assert chk.judge(meas, wrong)[0] == "FAIL"


def test_modeled_replay_passes_the_server_cap_to_the_simulator(monkeypatch):
    from twinloop import f3_blame
    seen = []

    def fake_simulate(mechanism, cohort, selected, policy, slos, **kwargs):
        seen.append(policy.global_max_inflight)
        class Group:
            def __init__(self, g):
                self.group, self.ttft_p95_s = g, 1.0
        return type("R", (), {"groups": [Group(f"{r}/") for r in {x.tenant for x in selected}]})()

    monkeypatch.setattr(f3_blame, "simulate", fake_simulate)
    reqs = [chk.TrafficRequest(req_id=f"{t}-0", ts=0.0, tenant=t, workload=t.lower(), prompt_tokens=280, max_tokens=128)
            for t in chk.TARGETS]
    meta = chk.TrafficMeta(name="x", duration_s=2.0, source="synthetic", n_requests=3)
    f3_blame.interference_replay(SimpleNamespace(mechanism_id="m"), meta, reqs, chk.SLOs(10, dict(chk.TARGETS)), server_cap=512)
    assert seen and set(seen) == {512}


def test_predict_only_needs_no_measurements_and_honours_server_cap(capsys, monkeypatch):
    seen = []
    monkeypatch.setattr(chk, "mechanism", lambda: SimpleNamespace(mechanism_id="m"))
    monkeypatch.setattr(chk, "modeled", lambda mech, flood, cap: seen.append((flood, cap)) or {"rise_s": {}})
    assert chk.main(["--predict-only", "--floods", "150", "350", "--server-cap", "2048"]) == 0
    assert seen == [(150, 2048), (350, 2048)]
    assert '"status": "MODELED"' in capsys.readouterr().out
