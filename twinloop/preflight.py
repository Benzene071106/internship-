"""Preflight checks for twinloop configuration, mechanism identity, and audit storage."""
from dataclasses import dataclass
import json
import math
from pathlib import Path
from typing import Any, Literal, Mapping
import yaml
from twinloop.audit import AuditStore
from twinloop.mechanism import Mechanism, MechanismMismatch, guard


GateState = Literal["PASS", "CANDIDATE", "FAIL"]
VALID_GATE_STATES = {"PASS", "CANDIDATE", "FAIL"}
DEFAULT_GATE_STATE_PATH = Path("configs/f1_gate_state.json")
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
    in_distribution: bool = False
    notice: str = CLEAN_DATA_NOTICE

    def format_summary(self) -> str:
        status_label = "OK" if self.ok else "FAIL"
        err_suffix = f" ({'; '.join(self.errors)})" if self.errors else ""
        return f"{status_label} [gate={self.gate_state}, verdict={self.verdict}, id={self.in_distribution}]{err_suffix} -- {self.notice}"


def load_gate_state(path: Path = DEFAULT_GATE_STATE_PATH) -> tuple[GateState, str | None]:
    if not path.exists():
        return "FAIL", f"missing gate state file: {path}"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return "FAIL", f"invalid gate state JSON ({path}): {exc}"
    state = raw.get("gate_state") if isinstance(raw, Mapping) else raw
    if not isinstance(state, str) or state not in VALID_GATE_STATES:
        return "FAIL", f"invalid gate_state value in {path}: {state!r}"
    return state, None


def _has_negative(*vals: float | None) -> bool:
    return any(v is not None and math.isfinite(v) and v < 0 for v in vals)


def evaluate_verdict(
    *,
    in_distribution: bool,
    c_over_kv: float | None = None,
    upper_bound_s: float | None = None,
    slo_target_s: float | None = None,
    gate_state_path: Path = DEFAULT_GATE_STATE_PATH,
    _gate_state: GateState | None = None,
) -> str:
    if _gate_state is not None:
        if _gate_state not in VALID_GATE_STATES:
            raise ValueError(f"Invalid gate state: {_gate_state!r}")
        effective_gate: GateState = _gate_state
    else:
        loaded_gate, gate_err = load_gate_state(gate_state_path)
        if gate_err is not None:
            return "FAIL"
        effective_gate = loaded_gate
    if _has_negative(c_over_kv, upper_bound_s, slo_target_s):
        return "INVALID"
    if c_over_kv is not None and math.isfinite(c_over_kv) and c_over_kv > 1.0:
        return "RISKY"
    has_bounds = (
        c_over_kv is not None and upper_bound_s is not None and slo_target_s is not None
        and all(math.isfinite(x) for x in (c_over_kv, upper_bound_s, slo_target_s))
    )
    if effective_gate == "PASS":
        if has_bounds and upper_bound_s > slo_target_s:
            return "RISKY"
        if has_bounds and upper_bound_s <= slo_target_s:
            return "SAFE" if in_distribution else "UNKNOWN"
        return "UNKNOWN"
    if effective_gate == "CANDIDATE":
        if has_bounds and upper_bound_s > slo_target_s:
            return "RISKY"
        if has_bounds and in_distribution and c_over_kv < 0.5 and upper_bound_s < slo_target_s:
            return "SAFE (provisional)"
        return "UNKNOWN"
    return "UNKNOWN"


def load_slo_config(path: Path) -> tuple[float, dict[str, dict[str, float]]]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    window_s = float(data["window_s"])
    raw_targets: Mapping[str, Any] = data.get("targets") or {}
    return window_s, {str(name): {str(k): float(v) for k, v in (cfg or {}).items()} for name, cfg in raw_targets.items()}


def run_preflight(
    *,
    slo_path: Path,
    expected_mechanism: Mechanism,
    live_config: Mapping[str, Any],
    in_distribution: bool,
    audit_store: AuditStore | None = None,
    subject: str = "preflight",
    gate_state_path: Path = DEFAULT_GATE_STATE_PATH,
    c_over_kv: float | None = None,
    upper_bound_s: float | None = None,
    slo_target_s: float | None = None,
) -> PreflightResult:
    errors: list[str] = []
    gate_state, gate_err = load_gate_state(gate_state_path)
    if gate_err is not None:
        errors.append(gate_err)
    if _has_negative(c_over_kv, upper_bound_s, slo_target_s):
        errors.append("negative metric bound or target")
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
        in_distribution=in_distribution, c_over_kv=c_over_kv,
        upper_bound_s=upper_bound_s, slo_target_s=slo_target_s, _gate_state=gate_state,
    )
    if audit_store is not None:
        audit_store.record_event(
            expected_mechanism.mechanism_id, subject,
            {"ok": ok, "errors": list(errors), "slo_window_s": window_s, "gate_state": gate_state,
             "verdict": verdict, "in_distribution": in_distribution, "notice": CLEAN_DATA_NOTICE},
        )
    return PreflightResult(
        ok=ok, mechanism_id=expected_mechanism.mechanism_id, slo_window_s=window_s,
        slo_targets=targets, errors=tuple(errors), gate_state=gate_state, verdict=verdict,
        in_distribution=in_distribution, notice=CLEAN_DATA_NOTICE,
    )
