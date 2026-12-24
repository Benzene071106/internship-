"""Versions of the server model: what each was checked on, which one is in use, and who decided that.

A version is the simulator's constants for one mechanism (GPU, model, vLLM version and settings). The history is in the
append-only audit store. A version is used only after a person activates it: the first one on written evidence, a later
one only if it beat the one in use on traffic that it was not fitted on.
"""
from __future__ import annotations

from dataclasses import asdict, replace
from hashlib import sha256
import json
from math import exp, log
from pathlib import Path
from statistics import median
from typing import Iterable, Mapping

from enginesim import Engine
from twinloop.audit import AuditFilter, AuditStore
from twinloop.drift import DriftConfig, metrics
from twinloop.f2_v4 import load_config
from twinloop.f3_incident import CONSTANTS
from twinloop.mechanism import Mechanism, guard
from twinloop.policy_changes import person
from twinloop.policy_sim import Policy
from twinloop.shadow import MIN_REQUESTS, WINDOW_S, Served, segments, shadow

SUBJECT = "server-model"
SCALE = (0.25, 4.0)  # how much faster or slower a refit may find the server


def file_hash(path) -> str | None:
    try:
        return sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


class Models:
    def __init__(self, store: AuditStore, mechanism: Mechanism):
        self.store, self.mechanism = store, mechanism
        self.config = json.loads(mechanism.canonical_config)

    def _record(self, action: str, by: str, **details) -> None:
        self.store.record_recalibration(self.mechanism.mechanism_id, SUBJECT, {"action": action, "by": person(by), **details})

    def _history(self) -> list:
        return self.store.query(AuditFilter(kind="recalibrations", mechanism_id=self.mechanism.mechanism_id, subject=SUBJECT))

    def all(self) -> dict[str, dict]:
        """version -> engine, margins, evidence, its last shadow result, and whether it is the one in use."""
        versions, in_use = {}, []
        for record in self._history():
            step = record.payload
            if step["action"] == "REGISTERED":
                versions.setdefault(step["version"], {"version": step["version"], "engine": Engine(**step["engine"]),
                                                      "margins": step["margins"], "evidence": {}, "shadow": None,
                                                      "registered": record.timestamp, "by": step["by"]})
                versions[step["version"]]["evidence"].update(step["evidence"])
            elif step["action"] == "SHADOWED":
                versions[step["version"]]["shadow"] = {k: step[k] for k in ("against", "better", "old", "new", "scale")}
            elif step["action"] == "ACTIVATED":
                in_use.append(step["version"])
            elif step["action"] == "ROLLED_BACK":
                in_use.pop()
        for version, model in versions.items():
            model["active"] = bool(in_use) and version == in_use[-1]
        self.earlier = in_use[:-1]
        return versions

    def get(self, version: str) -> dict:
        try:
            return self.all()[version]
        except KeyError:
            raise ValueError(f"there is no model version {version}") from None

    def in_use(self) -> dict | None:
        return next((model for model in self.all().values() if model["active"]), None)

    def active(self, live_config: Mapping) -> dict | None:
        """The version in use, or None. Raises MechanismMismatch when the server is not the one it describes."""
        guard(live_config, self.mechanism)
        return self.in_use()

    def register(self, engine: Engine, by: str, evidence: Iterable[Path] = (), margins: dict | None = None) -> str:
        margins = margins or load_config()["margins"]["light"]
        content = json.dumps([self.mechanism.mechanism_id, asdict(engine), margins], sort_keys=True, allow_nan=False)
        version = sha256(content.encode()).hexdigest()[:12]
        hashes = {str(path): file_hash(path) for path in evidence}
        if missing := [path for path, digest in hashes.items() if digest is None]:
            raise ValueError(f"cannot read the evidence: {', '.join(missing)}")
        self._record("REGISTERED", by, version=version, engine=asdict(engine), margins=margins, evidence=hashes)
        return version

    def changed_evidence(self, version: str) -> list[str]:
        return [path for path, digest in self.get(version)["evidence"].items() if file_hash(path) != digest]

    def shadowed(self, version: str, against: str, result: dict, by: str) -> None:
        self._record("SHADOWED", by, version=version, against=against, **result)

    def activate(self, version: str, by: str, reason: str | None = None) -> None:
        model, current = self.get(version), self.in_use()
        if model["active"]:
            raise ValueError(f"{version} is in use already")
        if changed := self.changed_evidence(version):
            raise ValueError(f"the evidence has changed since it was registered: {', '.join(changed)}")
        if current is None:
            if not model["evidence"]:
                raise ValueError("a first model needs evidence")
        elif not model["shadow"] or not model["shadow"]["better"] or model["shadow"]["against"] != current["version"]:
            raise ValueError(f"{version} has not beaten {current['version']} in a shadow test")
        self._record("ACTIVATED", by, version=version, reason=reason)

    def roll_back(self, by: str, reason: str) -> str:
        """Go back to the version that was in use before, whatever a test says."""
        self.all()
        if not self.earlier:
            raise ValueError("there is no earlier model in use to go back to")
        self._record("ROLLED_BACK", by, version=self.earlier[-1], reason=reason)
        return self.earlier[-1]


def faster_or_slower(engine: Engine, scale: float) -> Engine:
    """The same server with every step taking `scale` times as long."""
    return replace(engine, **{name: getattr(engine, name) * scale for name in CONSTANTS})


def fit_scale(rows: list[Served], engine: Engine, **options) -> float:
    """The scale at which predictions are neither too high nor too low in the median. Predictions grow with it, so halve."""
    low, high = SCALE
    for _ in range(9):  # to within 1%
        middle = exp((log(low) + log(high)) / 2)
        pairs = [p for p in shadow(rows, faster_or_slower(engine, middle), **options) if p["outside"] is None]
        if median(p["predicted"] / p["observed"] for p in pairs) < 1:
            low = middle
        else:
            high = middle
    return exp((log(low) + log(high)) / 2)


def refit(models: Models, rows: Iterable[Served], config: DriftConfig, by: str, *, policy: Policy = Policy(),
          window_s: float = WINDOW_S, min_requests: int = MIN_REQUESTS) -> dict:
    """Fit the speed of the server on the earlier half of the log, and test old and new on the later half.

    Registers the new version with its result. It does not put it into use: `Models.activate` needs a person."""
    current = models.in_use()
    if current is None:
        raise ValueError("no model is in use: register and activate one first")
    options = {"policy": policy, "window_s": window_s, "min_requests": min_requests}
    parts = segments(rows)

    def scored(part, engine):
        return [p for p in shadow(part, engine, current["margins"], **options) if p["outside"] is None]

    half = [[row for segment in chosen for row in segment] for chosen in (parts[:len(parts) // 2], parts[len(parts) // 2:])]
    counts = [len(scored(part, current["engine"])) if part else 0 for part in half]
    if min(counts) < config.min_pairs:
        raise ValueError(f"not enough data: {counts[0]} and {counts[1]} pairs in the two halves, {config.min_pairs} needed in each")
    scale = fit_scale(half[0], current["engine"], margins=current["margins"], **options)
    engine = faster_or_slower(current["engine"], scale)
    old, new = (metrics(scored(half[1], e)) for e in (current["engine"], engine))
    knee_worse = old["knee_median_ape"] is not None and new["knee_median_ape"] is not None and new["knee_median_ape"] > old["knee_median_ape"]
    better = old["median_ape"] - new["median_ape"] >= config.min_gain and new["coverage"] >= old["coverage"] and not knee_worse
    version = models.register(engine, by, margins=current["margins"])
    result = {"scale": scale, "better": better, "old": old, "new": new}
    models.shadowed(version, current["version"], result, by)
    return {"version": version, "against": current["version"], **result}
