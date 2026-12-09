from types import SimpleNamespace

import pytest

from twinloop.audit import AuditFilter, SQLiteAuditStore
from twinloop.mechanism import Mechanism
from twinloop.recalibrate import ModelRevision, Recalibration, ShadowSample, State, SweepEvidence, target_levels


SHAPE = (256, 64)
OTHER = (2048, 64)
CONFIG = dict(gpu_name="synthetic GPU", model="fixture", vllm_version="0.11.1",
              flags={"seed": 7}, max_num_batched_tokens=8192, max_model_len=4096,
              gpu_memory_utilization=0.85)
WINDOW = (ShadowSample(SHAPE, 64, 1, True), ShadowSample(SHAPE, 32, 1, False),
          ShadowSample(SHAPE, 16, 1, False))


class Curve:
    def __init__(self, values):
        self.values = values

    def predict(self, shape, concurrency):
        return dict(ttft_p95_s=self.values[concurrency], out_tok_per_s=1, queue_time_s=0.01)

    def kv_capacity(self, shape):
        return 128


@pytest.fixture
def fixture(tmp_path):
    clock = SimpleNamespace(now=20)
    mechanism = Mechanism.from_config(CONFIG)
    incumbent = ModelRevision(Curve({64: 1.2, 32: 2, 16: 2}), mechanism, "incumbent")
    candidate = Curve({64: 1.1, 32: 1.1, 16: 1.1})
    calls = []
    evidence = SweepEvidence(object(), mechanism.mechanism_id, "synthetic.csv")

    def fit(points):
        calls.append(points)
        return candidate

    audit = SQLiteAuditStore(tmp_path / "audit.sqlite", clock=lambda: clock.now)
    workflow = Recalibration(incumbent, SimpleNamespace(fit=fit), audit, improvement_margin=0.15,
                             timeout_s=10, proposal_dir=tmp_path / "proposals", clock=lambda: clock.now)
    return SimpleNamespace(workflow=workflow, incumbent=incumbent, candidate=candidate, calls=calls,
                           clock=clock, evidence=evidence, audit=audit)


def transitions(fixture):
    return [row.payload for row in fixture.audit.query(
        AuditFilter(kind="recalibrations", subject=fixture.workflow.attempt_id))]


def approved(fixture, knees=None):
    workflow = fixture.workflow
    workflow.detect_drift(knees or {SHAPE: 64})
    workflow.propose()
    assert workflow.approve("reviewer")
    return workflow


def test_manual_proposal_refit_and_promotion_audit(fixture):
    workflow = fixture.workflow
    workflow.detect_drift({SHAPE: 64})
    proposal = workflow.propose()
    assert proposal.name == "proposed_19700101T000020000000Z.txt"
    text = proposal.read_text(encoding="utf-8")
    assert "# REQUIRES HUMAN APPROVAL" in text and "256:64 48,64,80" in text
    assert workflow.state == State.PROPOSED and fixture.calls == []
    with pytest.raises(ValueError, match="WAITING_FOR_DATA"):
        workflow.refit(fixture.evidence, live_config=CONFIG)
    assert workflow.approve("reviewer")
    assert workflow.refit(fixture.evidence, live_config=CONFIG)
    assert fixture.calls == [fixture.evidence.points_df]
    assert workflow.shadow("synthetic-window", WINDOW, live_config=CONFIG)
    assert workflow.state == State.PROMOTED and workflow.incumbent.model is fixture.candidate
    assert workflow.incumbent.revision_id != fixture.incumbent.revision_id
    assert workflow.incumbent.mechanism.mechanism_id == fixture.incumbent.mechanism.mechanism_id
    events = transitions(fixture)
    assert [row["to"] for row in events] == [
        "DRIFT_DETECTED", "PROPOSED", "WAITING_FOR_DATA", "REFIT", "SHADOW", "PROMOTED"]
    assert events[2]["approved_by"] == "reviewer"
    assert events[-1]["candidate_revision"] == workflow.incumbent.revision_id


@pytest.mark.parametrize("reason", ["knee", "margin", "missing-knee"])
def test_shadow_rejection_preserves_incumbent(fixture, reason):
    if reason == "knee":
        fixture.candidate.values[64] = 1.3  # Overall improves, affected knee regresses.
    elif reason == "margin":
        fixture.candidate.values.update({32: 1.9, 16: 1.9})
    knees = {SHAPE: 64, OTHER: 192} if reason == "missing-knee" else {SHAPE: 64}
    workflow = approved(fixture, knees)
    assert workflow.refit(fixture.evidence, live_config=CONFIG)
    assert not workflow.shadow("synthetic-window", WINDOW, live_config=CONFIG)
    assert workflow.state == State.REJECTED and workflow.incumbent is fixture.incumbent
    assert transitions(fixture)[-1]["to"] == "REJECTED"


@pytest.mark.parametrize("phase", ["proposed", "approved"])
def test_timeout_never_calls_fitter(fixture, phase):
    workflow = fixture.workflow
    if phase == "proposed":
        workflow.detect_drift({SHAPE: 64})
        workflow.propose()
        fixture.clock.now = 30
        assert not workflow.approve("reviewer")
    else:
        approved(fixture)
        fixture.clock.now = 30
        assert not workflow.refit(fixture.evidence, live_config=CONFIG)
    assert workflow.state == State.REJECTED and fixture.calls == []
    assert "timed out" in transitions(fixture)[-1]["reason"]


@pytest.mark.parametrize("stage", ["refit", "shadow", "sweep"])
def test_mismatched_config_or_sweep_cannot_promote(fixture, stage):
    workflow = approved(fixture)
    mismatch = dict(CONFIG, flags={"seed": 8})
    if stage == "refit":
        assert not workflow.refit(fixture.evidence, live_config=mismatch)
        assert fixture.calls == []
    elif stage == "shadow":
        assert workflow.refit(fixture.evidence, live_config=CONFIG)
        assert not workflow.shadow("synthetic-window", WINDOW, live_config=mismatch)
    else:
        assert not workflow.refit(SweepEvidence(object(), "wrong", "fixture.csv"), live_config=CONFIG)
        assert fixture.calls == []
    assert workflow.incumbent is fixture.incumbent and workflow.state == State.REJECTED
    if stage != "sweep":
        assert transitions(fixture)[-1]["fields"] == ["flags.seed"]


def test_targets_never_leave_knee_band():
    for knee in range(1, 513):
        levels = target_levels(knee)
        assert knee in levels and all(0.75 * knee <= level <= 1.25 * knee for level in levels)
    with pytest.raises(ValueError):
        target_levels(0)

def test_unusable_fit_is_rejected_and_audited(fixture):
    workflow = approved(fixture)
    workflow.fitter = SimpleNamespace(fit=lambda points: None)
    assert not workflow.refit(fixture.evidence, live_config=CONFIG)
    assert workflow.state == State.REJECTED and workflow.incumbent is fixture.incumbent
    assert transitions(fixture)[-1]["reason"] == "refit failed"
