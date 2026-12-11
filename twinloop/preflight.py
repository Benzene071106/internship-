"""Preflight checks for twinloop configuration, mechanism identity, and audit storage."""
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping
import yaml
from twinloop.audit import AuditStore
from twinloop.mechanism import Mechanism, MechanismMismatch, guard


@dataclass(frozen=True)
class PreflightResult:
    ok: bool
    mechanism_id: str
    slo_window_s: float
    slo_targets: dict[str, dict[str, float]]
    errors: tuple[str, ...]


def load_slo_config(path: Path) -> tuple[float, dict[str, dict[str, float]]]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    window_s = float(data["window_s"])
    raw_targets: Mapping[str, Any] = data.get("targets") or {}
    targets = {str(name): {str(k): float(v) for k, v in (cfg or {}).items()} for name, cfg in raw_targets.items()}
    return window_s, targets


def run_preflight(*, slo_path: Path, expected_mechanism: Mechanism, live_config: Mapping[str, Any], audit_store: AuditStore | None = None, subject: str = "preflight") -> PreflightResult:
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
    if audit_store is not None:
        audit_store.record_event(expected_mechanism.mechanism_id, subject, {"ok": ok, "errors": list(errors), "slo_window_s": window_s})
    return PreflightResult(ok=ok, mechanism_id=expected_mechanism.mechanism_id, slo_window_s=window_s, slo_targets=targets, errors=tuple(errors))
