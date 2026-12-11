"""Recalibration gate evaluation and append-only audit recording."""
from dataclasses import dataclass
import math
from pathlib import Path
from typing import Any, Mapping
from twinloop.audit import AuditStore
from twinloop.mechanism import Mechanism
from twinloop.preflight import CLEAN_DATA_NOTICE, GateState, evaluate_verdict, run_preflight


@dataclass(frozen=True)
class RecalibrationDecision:
    ok: bool
    accepted: bool
    gate_state: GateState
    verdict: str
    mechanism_id: str
    errors: tuple[str, ...]
    notice: str = CLEAN_DATA_NOTICE

    def format_summary(self) -> str:
        state_label = "ACCEPTED" if self.accepted else ("REJECTED" if self.ok else "BLOCKED")
        err_suffix = f" ({'; '.join(self.errors)})" if self.errors else ""
        return f"{state_label} [gate={self.gate_state}, verdict={self.verdict}]{err_suffix} — {self.notice}"


def evaluate_recalibration(
    *,
    slo_path: Path,
    expected_mechanism: Mechanism,
    live_config: Mapping[str, Any],
    audit_store: AuditStore | None = None,
    subject: str = "recalibration",
    gate_state: GateState = "CANDIDATE",
    c_over_kv: float | None = None,
    upper_bound_s: float | None = None,
    slo_target_s: float | None = None,
    nested_loso_ape: float | None = None,
    max_loso_ape: float = 0.30,
) -> RecalibrationDecision:
    preflight = run_preflight(
        slo_path=slo_path,
        expected_mechanism=expected_mechanism,
        live_config=live_config,
        audit_store=None,
        subject=subject,
        gate_state=gate_state,
        c_over_kv=c_over_kv,
        upper_bound_s=upper_bound_s,
        slo_target_s=slo_target_s,
    )
    verdict = evaluate_verdict(
        gate_state,
        c_over_kv=c_over_kv,
        upper_bound_s=upper_bound_s,
        slo_target_s=slo_target_s,
    )
    finite_vals = all(
        v is None or math.isfinite(v)
        for v in (c_over_kv, upper_bound_s, slo_target_s, nested_loso_ape, max_loso_ape)
    )
    errors = list(preflight.errors)
    if not finite_vals:
        errors.append("non-finite recalibration metrics")
    ok = preflight.ok and not errors
    within_loso = nested_loso_ape is not None and nested_loso_ape <= max_loso_ape
    accepted = ok and within_loso and verdict in {"SAFE", "SAFE (provisional)"}
    if audit_store is not None:
        audit_store.record_recalibration(
            expected_mechanism.mechanism_id,
            subject,
            {
                "ok": ok,
                "accepted": accepted,
                "gate_state": gate_state,
                "verdict": verdict,
                "c_over_kv": c_over_kv,
                "upper_bound_s": upper_bound_s,
                "slo_target_s": slo_target_s,
                "nested_loso_ape": nested_loso_ape,
                "max_loso_ape": max_loso_ape,
                "errors": errors,
                "notice": CLEAN_DATA_NOTICE,
            },
        )
    return RecalibrationDecision(
        ok=ok,
        accepted=accepted,
        gate_state=gate_state,
        verdict=verdict,
        mechanism_id=expected_mechanism.mechanism_id,
        errors=tuple(errors),
        notice=CLEAN_DATA_NOTICE,
    )
