"""Twin verdict evaluation and append-only audit recording."""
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


@dataclass(frozen=True)
class TwinVerdict:
    ok: bool
    gate_state: GateState
    verdict: str
    mechanism_id: str
    errors: tuple[str, ...]
    in_distribution: bool = False
    notice: str = CLEAN_DATA_NOTICE

    def format_summary(self) -> str:
        base = "OK" if self.ok else "BLOCKED"
        err_suffix = f" ({'; '.join(self.errors)})" if self.errors else ""
        return f"{base} [gate={self.gate_state}, verdict={self.verdict}]{err_suffix} -- {self.notice}"


class TwinVerdictRunner:
    def __init__(
        self,
        *,
        slo_path: Path,
        expected_mechanism: Mechanism,
        audit_store: AuditStore | None = None,
        gate_state_path: Path = DEFAULT_GATE_STATE_PATH,
    ) -> None:
        self.slo_path = slo_path
        self.expected_mechanism = expected_mechanism
        self.audit_store = audit_store
        self.gate_state_path = gate_state_path

    def evaluate(
        self,
        *,
        live_config: Mapping[str, Any],
        subject: str,
        in_distribution: bool,
        c_over_kv: float | None = None,
        upper_bound_s: float | None = None,
        slo_target_s: float | None = None,
    ) -> TwinVerdict:
        preflight = run_preflight(
            slo_path=self.slo_path,
            expected_mechanism=self.expected_mechanism,
            live_config=live_config,
            in_distribution=in_distribution,
            audit_store=None,
            subject=subject,
            gate_state_path=self.gate_state_path,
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
        finite_metrics = all(
            v is None or math.isfinite(v)
            for v in (c_over_kv, upper_bound_s, slo_target_s)
        )
        errors = list(preflight.errors)
        if not finite_metrics:
            errors.append("non-finite verdict inputs")
        if _has_negative(c_over_kv, upper_bound_s, slo_target_s) and "negative metric bound or target" not in errors:
            errors.append("negative metric bound or target")
        ok = preflight.ok and not errors
        if self.audit_store is not None:
            self.audit_store.record_verdict(
                self.expected_mechanism.mechanism_id,
                subject,
                {
                    "ok": ok,
                    "gate_state": preflight.gate_state,
                    "verdict": verdict,
                    "in_distribution": in_distribution,
                    "c_over_kv": c_over_kv,
                    "upper_bound_s": upper_bound_s,
                    "slo_target_s": slo_target_s,
                    "errors": errors,
                    "notice": CLEAN_DATA_NOTICE,
                },
            )
        return TwinVerdict(
            ok=ok,
            gate_state=preflight.gate_state,
            verdict=verdict,
            mechanism_id=self.expected_mechanism.mechanism_id,
            errors=tuple(errors),
            in_distribution=in_distribution,
            notice=CLEAN_DATA_NOTICE,
        )
