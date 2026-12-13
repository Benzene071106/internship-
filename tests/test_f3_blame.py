from math import fsum
from types import SimpleNamespace

import pytest

from twinloop import f3_blame
from twinpipe.contracts import TrafficMeta, TrafficRequest
from twinpipe.outcomes import SLOs


def test_exact_shapley_golden_efficiency_and_null_player():
    games = {frozenset(): 0, frozenset({"A"}): 1, frozenset({"B"}): 3, frozenset({"A", "B"}): 8}
    calls = []
    def value(coalition, scale):
        calls.append((scale, coalition))
        return games[coalition & {"A", "B"}] * scale

    result = f3_blame.attribute(["A", "B", "C", "D"], value)
    assert result["shares_s"] == {"A": 3, "B": 5, "C": 0, "D": 0}
    assert fsum(result["shares_s"].values()) == result["excess_s"]
    assert len(calls) == len(set(calls)) == 48
    assert result == f3_blame.attribute(["D", "C", "B", "A"], value)


def test_symmetry_and_negative_marginal_share():
    assert f3_blame.attribute("AB", lambda coalition, scale: len(coalition) ** 2)["shares_s"] == {"A": 2, "B": 2}
    value = lambda coalition, scale: max(0, 5 * ("A" in coalition) - 2 * ("B" in coalition))
    assert f3_blame.attribute("AB", value)["shares_s"] == {"A": 4, "B": -1}


def test_rank_change_and_non_load_cause():
    def value(coalition, scale):
        return (scale if "A" in coalition else 0) + (1 if "B" in coalition else 0)

    assert f3_blame.attribute("AB", value)["confidence"] == "LOW_CONFIDENCE"
    result = f3_blame.attribute("AB", lambda coalition, scale: 1.5 + len(coalition))
    assert result["status"] == "NON_LOAD_CAUSE" and result["shares_s"] is None


@pytest.mark.parametrize("value", [-1, float("inf"), float("nan")])
def test_bad_simulator_output_fails_closed(value):
    with pytest.raises(ValueError, match="finite and nonnegative"):
        f3_blame.attribute("AB", lambda coalition, scale: value)


def test_replay_adapter_routes_groups_and_perturbs_arrival_rate(monkeypatch):
    groups = {"ChatGPT-API log": 3, "GPT-4-API log": 5}
    meta = TrafficMeta(name="fixture", duration_s=10, source="synthetic", n_requests=2)
    requests = [TrafficRequest(req_id=str(i), ts=i, tenant=tenant, workload="API log",
                               prompt_tokens=256, max_tokens=64)
                for i, tenant in enumerate(("ChatGPT", "GPT-4"))]
    times = []

    def predict(mechanism, meta, selected, policy, slos, **kwargs):
        assert kwargs["max_c"] == len(selected)
        times.extend(row.ts for row in selected if row.tenant == "GPT-4-API log")
        return SimpleNamespace(groups=[SimpleNamespace(group=f"{row.tenant}/",
                                                       ttft_p95_s=slos.targets[f"{row.tenant}/"] + 2)
                                       for row in selected])

    monkeypatch.setattr(f3_blame, "simulate", predict)
    result = f3_blame.explain_replay(SimpleNamespace(mechanism_id="fixture"), meta, requests, SLOs(targets=groups))
    assert result["source"] == "synthetic"
    assert result["shares_s"] == dict.fromkeys(groups, 1)
    assert sorted(set(times)) == pytest.approx(sorted([1, 1 / 0.9, 1 / 1.1]))
