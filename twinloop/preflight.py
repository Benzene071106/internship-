"""Preflight checks for twinloop configuration, mechanism identity, and audit storage."""
from dataclasses import dataclass
import math
from pathlib import Path
from typing import Any, Literal, Mapping
import yaml
from twinloop.audit import AuditStore
from twinloop.mechanism import Mechanism, MechanismMismatch, guard


GateState = Literal["PASS", "CANDIDATE", "FAIL"]
VALID_GATE_STATES = {"PASS", "CANDIDATE", "FAIL"}
CLEAN_DATA_NOTICE = "twin not validated on clean data"


@dataclass(frozen=True)
class PreflightResult:
    ok: bool
    mechanism_id: str
    slo_window_s: float
    slo_targets: dict[str, dict[str, float]]
    errors: tuple[str, ...]
    gate_state: GateState = "CANDIDATE"
    verdict: str = "UNKNOWN"
    notice: str = CLEAN_DATA_NOTICE

    def format_summary(self) -> str:
        status_label = "OK" if self.ok else "FAIL"
        return f"{status_label} [gate={self.gate_state}, verdict={self.verdict}] — {self.notice}"


def evaluate_verdict(
    gate_state: GateState,
    *,
    c_over_kv: float | None = None,
    upper_bound_s: float | None = None,
    slo_target_s: float | None = None,
) -> str:
    if gate_state not in VALID_GATE_STATES:
        raise ValueError(f"Invalid gate state: {gate_state!r}")
    has_bounds = (
        c_over_kv is not None
        and upper_bound_s is not None
        and slo_target_s is not None
        and all(math.isfinite(x) for x in (c_over_kv, upper_bound_s, slo_target_s))
    )
    if gate_state == "PASS":
        if has_bounds and upper_bound_s <= slo_target_s:
            return "SAFE"
        if has_bounds and upper_bound_s > slo_target_s:
            return "RISKY"
        return "UNKNOWN"
    if gate_state == "CANDIDATE":
        if has_bounds and c_over_kv < 0.5 and upper_bound_s < slo_target_s:
            return "SAFE (provisional)"
        if has_bounds and upper_bound_s > slo_target_s:
            return "RISKY"
        return "UNKNOWN"
    return "UNKNOWN"


def load_slo_config(path: Path) -> tuple[float, dict[str, dict[str, float]]]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    window_s = float(data["window_s"])
    raw_targets: Mapping[str, Any] = data.get("targets") or {}
    targets = {str(name): {str(k): float(v) for k, v in (cfg or {}).items()} for name, cfg in raw_targets.items()}
    return window_s, targets


def run_preflight(
    *,
    slo_path: Path,
    expected_mechanism: Mechanism,
    live_config: Mapping[str, Any],
    audit_store: AuditStore | None = None,
    subject: str = "preflight",
    gate_state: GateState = "CANDIDATE",
    c_over_kv: float | None = None,
    upper_bound_s: float | None = None,
    slo_target_s: float | None = None,
) -> PreflightResult:
    if gate_state not in VALID_GATE_STATES:
        raise ValueError(f"Invalid gate state: {gate_state!r}")
    errors: list[str] = []
    window_s = 0.0
    targets: dict[str, dict[str, float]] = {}
    try:
        window_s, targets = load_slo_config(slo_path)
        if window_s <= 0 or not targets:
            errors.append("invalid SLO configuration")
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError) as exc:
        errors.append(f"SLO load error: {exc}")
    try:
        guard(live_config, expected_mechanism)
    except MechanismMismatch as exc:
        errors.append(str(exc))
    ok = not errors
    verdict = evaluate_verdict(
        gate_state,
        c_over_kv=c_over_kv,
        upper_bound_s=upper_bound_s,
        slo_target_s=slo_target_s,
    )
    if audit_store is not None:
        audit_store.record_event(
            expected_mechanism.mechanism_id,
            subject,
            {
                "ok": ok,
                "errors": list(errors),
                "slo_window_s": window_s,
                "gate_state": gate_state,
                "verdict": verdict,
                "notice": CLEAN_DATA_NOTICE,
            },
        )
    return PreflightResult(
        ok=ok,
        mechanism_id=expected_mechanism.mechanism_id,
        slo_window_s=window_s,
        slo_targets=targets,
        errors=tuple(errors),
        gate_state=gate_state,
        verdict=verdict,
        notice=CLEAN_DATA_NOTICE,
    )
