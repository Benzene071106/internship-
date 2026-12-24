"""What the command line and the Console's Studio share: the model in use, how far to trust it, and policy comparisons."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from typing import Iterable, Mapping

from pydantic import BaseModel, ConfigDict, Field
import yaml

from enginesim import Engine
from twinloop.audit import AuditFilter
from twinloop.drift import DriftConfig, assess, load_drift_config
from twinloop.models import Models
from twinloop.policy_changes import person
from twinloop.policy_sim import Policy, Team, compare
from twinloop.shadow import Served, shadow

SUBJECT = "model-shadow"
LEVELS = (0.75, 0.9, 1.0, 1.1, 1.25)  # of the load that just fills the KV cache
MAX_TEAMS, MAX_POLICIES = 5, 4


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid")
    teams: dict[str, Team] = Field(min_length=1, max_length=MAX_TEAMS)
    policies: dict[str, dict | None] = Field(default_factory=dict, max_length=MAX_POLICIES)


def parse_scenario(data) -> tuple[dict[str, Team], list[Policy]]:
    scenario = Scenario.model_validate(data)
    return scenario.teams, [Policy.from_settings(name, settings or {}) for name, settings in scenario.policies.items()]


def load_scenario(text: str) -> tuple[dict[str, Team], list[Policy]]:
    try:
        return parse_scenario(yaml.safe_load(text))
    except yaml.YAMLError:
        raise ValueError("the scenario is not valid YAML") from None


def shadow_pairs(models: Models, version: str | None) -> list[dict]:
    """All pairs of one version in order of time. A window that was compared twice counts once, with its last result."""
    pairs = {}
    for record in models.store.query(AuditFilter(kind="events", mechanism_id=models.mechanism.mechanism_id, subject=SUBJECT)):
        if record.payload["version"] == version:
            pairs.update({(p["start"], p["team"]): p for p in record.payload["pairs"]})
    return [pairs[key] for key in sorted(pairs)]


def model_status(models: Models, live_config: Mapping, config: DriftConfig | None = None) -> dict:
    """The model that answers, and how well it has described the real server so far. This is the confidence to show."""
    model = models.active(live_config)
    version = model["version"] if model else None
    pairs = shadow_pairs(models, version)
    return {"version": version, "source": "activated version" if model else "reviewed default, no version activated",
            "pairs_seen": len(pairs), **assess(pairs, config or load_drift_config())}


def compare_policies(models: Models, live_config: Mapping, teams: dict[str, Team], policies: Iterable[Policy],
                     config: DriftConfig | None = None) -> dict:
    """`policy_sim.compare` with the model in use. A model that has drifted gives no numbers."""
    status, model = model_status(models, live_config, config), models.in_use()
    if status["state"] == "DRIFT":
        reason = f"the model has drifted from the server: {'; '.join(status['reasons']) or 'see the shadow results'}"
        return {"kind": "MODELED", "best": None, "model": status,
                "scenario": {name: team.model_dump() for name, team in sorted(teams.items())},
                "policies": [{"policy": {"name": p.name, **p.settings()}, "gpu_tested": False, "verdict": "UNKNOWN",
                              "reason": reason, "teams": {}} for p in policies]}
    found = compare(teams, policies, model["engine"] if model else None, model["margins"] if model else None)
    return {**found, "model": status}


def resweep_proposal(rows: list[Served], engine: Engine, why: str) -> str:
    """Which cells to measure again, as text for a person. Every line is a comment, so nobody can run it by accident."""
    lines = ["# REQUIRES HUMAN APPROVAL. This is a proposal, not a queue: nothing in it runs by itself.",
             f"# Why: the server model has drifted ({why}).",
             "# Measure these loads again, around the point where the KV cache is full, then refit:"]
    for team in sorted({r.team for r in rows}):
        prompt, output = (round(median(getattr(r, name) for r in rows if r.team == team)) for name in ("prompt", "output"))
        full = engine.kv_tokens / (prompt + output)
        lines.append(f"#   {team}: prompt {prompt}, output {output}, concurrency {', '.join(str(max(1, round(full * x))) for x in LEVELS)}")
    return "\n".join(lines) + "\n"


def watch(models: Models, rows: list[Served], by: str, folder: Path, config: DriftConfig | None = None,
          live_config: Mapping | None = None, **options) -> dict:
    """One shadow run: compare, record, and on drift write a proposal into `folder`. Changes nothing on the server."""
    by, config = person(by), config or load_drift_config()
    live_config = live_config if live_config is not None else models.config
    model = models.active(live_config)
    engine, margins, version = (model["engine"], model["margins"], model["version"]) if model else (Engine(), None, None)
    pairs = shadow(rows, engine, margins, **options)
    models.store.record_event(models.mechanism.mechanism_id, SUBJECT,
                              {"version": version, "by": by, "requests": len(rows), "enforced": False, "pairs": pairs})
    status = model_status(models, live_config, config)
    proposal = None
    if status["state"] == "DRIFT":
        proposal = f"proposed_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.txt"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / proposal).write_text(resweep_proposal(rows, engine, "; ".join(status["reasons"])), encoding="utf-8")
        models.store.record_recalibration(models.mechanism.mechanism_id, SUBJECT,
                                          {"action": "SWEEP_PROPOSED", "by": by, "version": version, "file": proposal,
                                           "reasons": status["reasons"]})
    return {**status, "new_pairs": len(pairs), "proposal": proposal}
