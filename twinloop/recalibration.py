"""Recalibration gate evaluation and append-only audit recording."""
from dataclasses import dataclass
import math
from pathlib import Path
from typing import Any, Mapping
from twinloop.audit import AuditStore
from twinloop.mechanism import Mechanism
from twinloop.preflight import (
    CLEAN_DATA_NOTICE,
    DEFAULT_GATE_STATE_PATH,
    GateState,
    _has_negative,
    evaluate_verdict,
    run_preflight,
)


MAX_LOSO_APE = 0.30


@dataclass(frozen=True)
class RecalibrationDecision:
    ok: bool
    accepted: bool
    gate_state: GateState
    verdict: str
    mechanism_id: str
    errors: tuple[str, ...]
    in_distribution: bool = False
    notice: str = CLEAN_DATA_NOTICE

    def format_summary(self) -> str:
        state_label = "ACCEPTED" if self.accepted else ("REJECTED" if self.ok else "BLOCKED")
        err_suffix = f" ({'; '.join(self.errors)})" if self.errors else ""
        return f"{state_label} [gate={self.gate_state}, verdict={self.verdict}]{err_suffix} -- {self.notice}"


def evaluate_recalibration(
    *,
    slo_path: Path,
    expected_mechanism: Mechanism,
    live_config: Mapping[str, Any],
    in_distribution: bool,
    audit_store: AuditStore | None = None,
    subject: str = "recalibration",
    gate_state_path: Path = DEFAULT_GATE_STATE_PATH,
    c_over_kv: float | None = None,
    upper_bound_s: float | None = None,
    slo_target_s: float | None = None,
    locked_model_ape: float | None = None,
    nested_loso_ape: float | None = None,
) -> RecalibrationDecision:
    preflight = run_preflight(
        slo_path=slo_path,
        expected_mechanism=expected_mechanism,
        live_config=live_config,
        in_distribution=in_distribution,
        audit_store=None,
        subject=subject,
        gate_state_path=gate_state_path,
        c_over_kv=c_over_kv,
        upper_bound_s=upper_bound_s,
        slo_target_s=slo_target_s,
    )
    verdict = evaluate_verdict(
        in_distribution=in_distribution,
        c_over_kv=c_over_kv,
        upper_bound_s=upper_bound_s,
        slo_target_s=slo_target_s,
        _gate_state=preflight.gate_state,
    )
    finite_vals = all(
        v is None or math.isfinite(v)
        for v in (c_over_kv, upper_bound_s, slo_target_s, locked_model_ape, nested_loso_ape)
    )
    errors = list(preflight.errors)
    if not finite_vals:
        errors.append("non-finite recalibration metrics")
    if _has_negative(c_over_kv, upper_bound_s, slo_target_s, locked_model_ape, nested_loso_ape) and "negative metric bound or target" not in errors:
        errors.append("negative metric bound or target")
    ok = preflight.ok and not errors
    within_loso = locked_model_ape is not None and locked_model_ape <= MAX_LOSO_APE
    accepted = ok and (preflight.gate_state == "PASS") and within_loso
    if audit_store is not None:
        audit_store.record_recalibration(
            expected_mechanism.mechanism_id,
            subject,
            {
                "ok": ok,
                "accepted": accepted,
                "gate_state": preflight.gate_state,
                "verdict": verdict,
                "in_distribution": in_distribution,
                "c_over_kv": c_over_kv,
                "upper_bound_s": upper_bound_s,
                "slo_target_s": slo_target_s,
                "locked_model_ape": locked_model_ape,
                "nested_loso_ape": nested_loso_ape,
                "max_loso_ape": MAX_LOSO_APE,
                "errors": errors,
                "notice": CLEAN_DATA_NOTICE,
            },
        )
    return RecalibrationDecision(
        ok=ok,
        accepted=accepted,
        gate_state=preflight.gate_state,
        verdict=verdict,
        mechanism_id=expected_mechanism.mechanism_id,
        errors=tuple(errors),
        in_distribution=in_distribution,
        notice=CLEAN_DATA_NOTICE,
    )
