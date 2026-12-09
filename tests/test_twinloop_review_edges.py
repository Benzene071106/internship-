"""Deterministic edge cases for the Phase 1 interfaces and queueing model."""
import math

import pytest

from twinloop.audit import AuditFilter, SQLiteAuditStore
from twinloop.drift import DriftConfig, DriftTracker, Observation
from twinloop.mechanism import Mechanism, MechanismMismatch, guard
from twinloop import openloop


def test_review_guard_rejects_missing_fields_and_distinguishes_flag_types():
    config = dict(gpu_name="fixture", model="fixture", vllm_version="0.11.1",
                  flags={"seed": 1}, max_num_batched_tokens=8192,
                  max_model_len=4096, gpu_memory_utilization=0.85)
    mechanism = Mechanism.from_config(config)
    incomplete = dict(config)
    del incomplete["max_model_len"]
    with pytest.raises(MechanismMismatch) as error:
        guard(incomplete, mechanism)
    assert error.value.keys == ("max_model_len",)
    with pytest.raises(MechanismMismatch) as error:
        guard(dict(config, flags={"seed": True}), mechanism)
    assert error.value.keys == ("flags.seed",)
    assert Mechanism.from_config(dict(config, flags={"seed": True})).mechanism_id != mechanism.mechanism_id


def test_review_bad_audit_write_does_not_consume_id_or_escape_time_bounds(tmp_path):
    audit = SQLiteAuditStore(tmp_path / "audit.sqlite", clock=lambda: 10)
    with pytest.raises(ValueError):
        audit.record_verdict("fixture", "subject", {"error": math.inf})
    assert audit.record_verdict("fixture", "subject", {"verdict": "ALLOW"}) == 1
    assert audit.query(AuditFilter(until=10)) == []
    assert audit.query(AuditFilter(since=10, until=11))[0].id == 1
    assert audit.query(AuditFilter(mechanism_id="different")) == []


def test_review_ood_recovery_does_not_clear_in_distribution_drift():
    tracker = DriftTracker(DriftConfig(1, 2))
    severe = Observation(2, 1, "knee", "in_dist")
    good_ood = Observation(1, 1, "other", "ood", (1, 1))
    assert not tracker.add(severe).needs_recalibration
    assert tracker.add(severe).needs_recalibration
    assert tracker.add(good_ood).coverage == 1
    assert tracker.add(good_ood).sharpness == 0
    assert tracker.needs_recalibration


class OneServer:
    def __init__(self, service_s):
        self.service_s = service_s

    def kv_capacity(self, shape):
        return 1

    def predict(self, shape, concurrency):
        assert concurrency == 1
        return {"out_tok_per_s": shape[1] / self.service_s, "ttft_p95_s": 0.25, "queue_time_s": 0.125}


@pytest.mark.parametrize(("rho", "service_s", "seed"), [(0.25, 1.0, 23), (0.70, 2.0, 37)])
def test_review_des_matches_md1_with_three_percent_relative_tolerance(rho, service_s, seed):
    # E[Wq] for rho=lambda*s with deterministic service and one FIFO server.
    expected_wait = rho * service_s / (2 * (1 - rho))
    actual = openloop.simulate(OneServer(service_s), (8, 1), rho / service_s,
                               450_000, seed, warmup=2_000)
    assert actual.max_inflight == 1
    assert actual.mean_queue_wait_s == pytest.approx(expected_wait, rel=0.03)


def test_review_drain_does_not_count_late_completion_as_window_throughput(monkeypatch):
    monkeypatch.setattr(openloop, "poisson_arrivals", lambda *args: iter([0.9]))
    result = openloop.simulate(OneServer(1), (8, 1), 1, 1, 7)
    assert result.arrivals == 1 and result.completions == 0
    assert result.req_per_s == result.out_tok_per_s == 0
    assert result.ttft_p95_s == 0.125 and result.mean_queue_wait_s == 0


def test_review_empty_des_window_does_not_invent_latency(monkeypatch):
    monkeypatch.setattr(openloop, "poisson_arrivals", lambda *args: iter([]))
    result = openloop.simulate(OneServer(1), (8, 1), 1, 1, 7)
    assert result.arrivals == result.completions == 0
    assert result.ttft_p95_s is None and result.mean_queue_wait_s is None
