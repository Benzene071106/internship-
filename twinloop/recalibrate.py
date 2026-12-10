"""Human-approved re-sweep proposals and offline shadow promotion."""
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
import hashlib
import math
from pathlib import Path
from statistics import median
from time import time
from typing import Callable, Mapping, Sequence
from uuid import uuid4

from .audit import AuditStore
from .drift import absolute_percentage_error
from .interfaces import CurveFitter, CurveModel, Shape
from .mechanism import Mechanism, MechanismMismatch, guard


class State(str, Enum):
    IDLE = "IDLE"
    DRIFT_DETECTED = "DRIFT_DETECTED"
    PROPOSED = "PROPOSED"
    WAITING_FOR_DATA = "WAITING_FOR_DATA"
    REFIT = "REFIT"
    SHADOW = "SHADOW"
    PROMOTED = "PROMOTED"
    REJECTED = "REJECTED"


@dataclass(frozen=True)
class ModelRevision:
    model: CurveModel
    mechanism: Mechanism
    revision_id: str


@dataclass(frozen=True)
class SweepEvidence:
    points_df: object
    mechanism_id: str
    source: str


@dataclass(frozen=True)
class ShadowSample:
    shape: Shape
    concurrency: int
    observed_ttft_p95_s: float
    knee: bool


def target_levels(knee: int) -> tuple[int, ...]:
    if type(knee) is not int or knee <= 0:
        raise ValueError("knee must be a positive integer")
    return tuple(sorted({(3 * knee + 3) // 4, knee, (5 * knee) // 4}))


class Recalibration:
    def __init__(self, incumbent: ModelRevision, fitter: CurveFitter, audit: AuditStore, *,
                 improvement_margin: float, timeout_s: float, proposal_dir: Path = Path("b200/queues"),
                 clock: Callable[[], float] = time):
        if not math.isfinite(improvement_margin) or improvement_margin <= 0:
            raise ValueError("improvement_margin must be positive and finite")
        if not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("timeout_s must be positive and finite")
        self.incumbent, self.fitter, self.audit = incumbent, fitter, audit
        self.improvement_margin, self.timeout_s = improvement_margin, timeout_s
        self.proposal_dir, self.clock = proposal_dir, clock
        self.attempt_id = uuid4().hex
        self.state = State.IDLE
        self.proposal: Path | None = None
        self.deadline: float | None = None
        self.targets: dict[Shape, tuple[int, ...]] = {}
        self.candidate: CurveModel | None = None
        self.evidence_source: str | None = None

    def _require(self, state: State) -> None:
        if self.state != state:
            raise ValueError(f"{state.value} required (current state: {self.state.value})")

    def _transition(self, new: State, **details) -> None:
        self.audit.record_recalibration(self.incumbent.mechanism.mechanism_id, self.attempt_id, {
            "from": self.state.value, "to": new.value, "incumbent_revision": self.incumbent.revision_id,
            **details,
        })
        self.state = new

    def _guard(self, live_config: Mapping) -> bool:
        try:
            guard(live_config, self.incumbent.mechanism)
        except MechanismMismatch as exc:
            self._transition(State.REJECTED, reason="serving configuration mismatch", fields=exc.keys)
            return False
        except (TypeError, ValueError):
            self._transition(State.REJECTED, reason="invalid serving configuration")
            return False
        return True

    def detect_drift(self, knees: Mapping[Shape, int]) -> None:
        self._require(State.IDLE)
        if not knees or any(len(shape) != 2 or any(type(length) is not int or length <= 0 for length in shape)
                            for shape in knees):
            raise ValueError("At least one affected shape with positive integer lengths is required")
        targets = {shape: target_levels(knee) for shape, knee in sorted(knees.items())}
        self._transition(State.DRIFT_DETECTED, targets=[{"shape": shape, "levels": levels}
                                                        for shape, levels in targets.items()])
        self.targets = targets

    def propose(self) -> Path:
        self._require(State.DRIFT_DETECTED)
        timestamp = self.clock()
        stamp = datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        self.proposal_dir.mkdir(parents=True, exist_ok=True)
        path = self.proposal_dir / f"proposed_{stamp}.txt"
        with path.open("x", encoding="utf-8", newline="\n") as file:
            print("# REQUIRES HUMAN APPROVAL", file=file)
            print("# Proposal only. Shape and target concurrency for manual review.", file=file)
            print(f"# Mechanism: {self.incumbent.mechanism.mechanism_id}", file=file)
            print(f"# Recalibration attempt: {self.attempt_id}", file=file)
            for (prompt, output), levels in self.targets.items():
                print(f"{prompt}:{output} " + ",".join(map(str, levels)), file=file)
        deadline = timestamp + self.timeout_s
        self._transition(State.PROPOSED, proposal=path.name, deadline=deadline)
        self.proposal, self.deadline = path, deadline
        return path

    def check_timeout(self) -> bool:
        if self.state in (State.PROPOSED, State.WAITING_FOR_DATA) and self.clock() >= self.deadline:
            self._transition(State.REJECTED, reason="timed out waiting for approval or sweep evidence")
            return True
        return False

    def approve(self, approved_by: str) -> bool:
        self._require(State.PROPOSED)
        if not approved_by.strip():
            raise ValueError("approver is required")
        if self.check_timeout():
            return False
        self._transition(State.WAITING_FOR_DATA, approved_by=approved_by, proposal=self.proposal.name)
        return True

    def refit(self, evidence: SweepEvidence, *, live_config: Mapping) -> bool:
        self._require(State.WAITING_FOR_DATA)
        if self.check_timeout() or not self._guard(live_config):
            return False
        if evidence.mechanism_id != self.incumbent.mechanism.mechanism_id or not evidence.source.strip():
            self._transition(State.REJECTED, reason="missing or mismatched sweep provenance")
            return False
        self._transition(State.REFIT, evidence_source=evidence.source)
        try:
            candidate = self.fitter.fit(evidence.points_df)
            if not callable(getattr(candidate, "predict", None)) or not callable(getattr(candidate, "kv_capacity", None)):
                raise TypeError("fitter did not return a curve model")
        except Exception as exc:
            self._transition(State.REJECTED, reason="refit failed", error_type=type(exc).__name__)
            return False
        self.candidate = candidate
        self.evidence_source = evidence.source
        return True

    def shadow(self, window_id: str, latest: Sequence[ShadowSample], *, live_config: Mapping) -> bool:
        self._require(State.REFIT)
        if not window_id.strip():
            raise ValueError("shadow window identifier is required")
        if not self._guard(live_config):
            return False
        self._transition(State.SHADOW, window_id=window_id, samples=len(latest))

        incumbent_errors, candidate_errors = [], []
        knee_errors = {shape: ([], []) for shape in self.targets}
        try:
            for row in latest:
                if (not math.isfinite(row.observed_ttft_p95_s) or row.observed_ttft_p95_s <= 0
                        or type(row.concurrency) is not int or row.concurrency <= 0):
                    raise ValueError("invalid shadow sample")
                old = self.incumbent.model.predict(row.shape, row.concurrency)["ttft_p95_s"]
                new = self.candidate.predict(row.shape, row.concurrency)["ttft_p95_s"]
                if not all(math.isfinite(value) and value >= 0 for value in (old, new)):
                    raise ValueError("invalid shadow prediction")
                a = absolute_percentage_error(old, row.observed_ttft_p95_s)
                b = absolute_percentage_error(new, row.observed_ttft_p95_s)
                incumbent_errors.append(a)
                candidate_errors.append(b)
                if row.knee and row.shape in knee_errors:
                    knee_errors[row.shape][0].append(a)
                    knee_errors[row.shape][1].append(b)
        except (TypeError, ValueError, KeyError, RuntimeError) as exc:
            self._transition(State.REJECTED, reason="unusable shadow evidence", error_type=type(exc).__name__)
            return False

        if not latest or any(not old for old, _ in knee_errors.values()):
            self._transition(State.REJECTED, reason="shadow window does not cover every affected knee")
            return False
        before, after = median(incumbent_errors), median(candidate_errors)
        knee = [{"shape": shape, "incumbent_ape": median(old), "candidate_ape": median(new)}
                for shape, (old, new) in knee_errors.items()]
        scores = dict(window_id=window_id, incumbent_ape=before, candidate_ape=after, knees=knee,
                      improvement_margin=self.improvement_margin)
        if after > 0.30:
            self._transition(State.REJECTED, reason="candidate exceeds fixed median APE gate",
                             median_ape_limit=0.30, **scores)
            return False
        if before - after < self.improvement_margin or any(
                item["candidate_ape"] > item["incumbent_ape"] for item in knee):
            self._transition(State.REJECTED, reason="shadow improvement or knee criterion not met", **scores)
            return False

        # A refit changes the curve revision. The compatibility fingerprint still
        # identifies exactly the same live serving configuration.
        revision = hashlib.sha256(
            f"{self.incumbent.revision_id}:{self.attempt_id}:{self.evidence_source}".encode("utf-8")
        ).hexdigest()
        self._transition(State.PROMOTED, candidate_revision=revision, **scores)
        self.incumbent = ModelRevision(self.candidate, self.incumbent.mechanism, revision)
        return True
