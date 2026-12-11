"""Twin verdict evaluation and append-only audit recording."""
from dataclasses import dataclass
import math
from pathlib import Path
from typing import Any, Mapping
from twinloop.audit import AuditStore
from twinloop.mechanism import Mechanism
from twinloop.preflight import CLEAN_DATA_NOTICE, GateState, evaluate_verdict, run_preflight


@dataclass(frozen=True)
class TwinVerdict:
    ok: bool
    gate_state: GateState
    verdict: str
    mechanism_id: str
    errors: tuple[str, ...]
    notice: str = CLEAN_DATA_NOTICE

    def format_summary(self) -> str:
        base = "PASS" if self.ok else "BLOCKED"
        err_suffix = f" ({'; '.join(self.errors)})" if self.errors else ""
        return f"{base} [{self.gate_state} - — {self.notice}"


class TwinVerdictRunner:
    def __init__(
        self,
        *,
        slo_path: Path,
        expected_mechanism: Mechanism,
        audit_store: AuditStore | None = None,
        gate_state: GateState = "CANDIDATE",
    ) -> None:
        self.slo_path = slo_path
        self.expected_mechanism = expected_mechanism
        self.audit_store = audit_store
        self.gate_state = gate_state

    def evaluate(
        self,
        *,
        live_config: Mapping[str, Any],
        subject: str,
        c_over_kv: float | None = None,
        upper_bound_s: float | None = None,
        slo_target_s: float | None = None,
    ) -> TwinVerdict:
        preflight = run_preflight(
            slo_path=self.slo_path,
            expected_mechanism=self.expected_mechanism,
            live_config=live_config,
            audit_store=None,
            subject=subject,
            gate_state=self.gate_state,
            c_over_kv=c_over_kv,
            upper_bound_s=upper_bound_s,
            slo_target_s=slo_target_s,
        )
        verdict = evaluate_verdict(
            self.gate_state,
            c_over_kv=c_over_kv,
            upper_bound_s=upper_bound_s,
            slo_target_s=slo_target_s,
        )
        finite_metrics = all(
            v is None or math.isfinite(v)
            for v in (c_over_kv, upper_bound_s, slo_target_s)
        )
        errors = list(preflight.errors)
        if not finite_metrics:
            errors.append("non-finite verdict inputs")
        ok = preflight.ok and not errors
        if self.audit_store is not None:
            self.audit_store.record_verdict(
                self.expected_mechanism.mechanism_id,
                subject,
                {
                    "ok": ok,
                    "gate_state": self.gate_state,
                    "verdict": verdict,
                    "c_over_kv": c_over_kv,
                    "upper_bound_s": upper_bound_s,
                    "slo_target_s": slo_target_s,
                    "errors": errors,
                    "notice": CLEAN_DATA_NOTICE,
                },
            )
        return TwinVerdict(
            ok=ok,
            gate_state=self.gate_state,
            verdict=verdict,
            mechanism_id=self.expected_mechanism.mechanism_id,
            errors=tuple(errors),
            notice=CLEAN_DATA_NOTICE,
        )
