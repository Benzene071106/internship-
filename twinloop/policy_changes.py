"""Propose, approve, apply and roll back a Gateway policy. Nothing here runs by itself: every step has a person's name.

    PROPOSED -> APPROVED -> APPLIED -> ROLLED_BACK
            \\-> REJECTED (also after approval)

The steps are events in the append-only audit store. Only `group_limits` and `fair_queue` in gateway.yaml are rewritten,
so a change cannot carry anything else along, and rolling back cannot bring back a key that was revoked meanwhile.
A running Gateway follows `group_limits` within a few seconds. A change of `fair_queue` needs a restart.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import tempfile

import yaml

from gateway.app import GatewayConfigLoader, load_config
from twinloop.audit import AuditFilter, AuditStore
from twinloop.policy_sim import PASS, Policy

SUBJECT = "policy-change"
SETTINGS = ("group_limits", "fair_queue")
FROM = {"APPROVED": ("PROPOSED",), "REJECTED": ("PROPOSED", "APPROVED"), "APPLIED": ("APPROVED",),
        "ROLLED_BACK": ("APPLIED",)}
MAX_NAME, MAX_REASON = 100, 1000


def read_settings(text: str) -> dict:
    """The two policy settings of a gateway.yaml, in one form however they were written."""
    try:
        data = yaml.load(text, Loader=GatewayConfigLoader)
    except yaml.YAMLError:
        raise ValueError("gateway.yaml is not valid YAML") from None
    if not isinstance(data, dict):
        raise ValueError("gateway.yaml must be a mapping")
    return Policy.from_settings("current", {key: data[key] for key in SETTINGS if key in data}).settings()


def with_settings(text: str, settings: dict) -> str:
    """The same file with other policy settings. Every other line stays as it is, comments included."""
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    if not isinstance(root, yaml.MappingNode) or root.flow_style:
        raise ValueError("gateway.yaml must have one setting per line")
    lines = text.splitlines(keepends=True)
    starts = [key.start_mark.line for key, _ in root.value] + [len(lines)]
    drop, at = set(), None
    for (key, _), start, end in zip(root.value, starts, starts[1:]):
        if key.value in SETTINGS:
            while lines[end - 1].startswith("#") or not lines[end - 1].strip():
                end -= 1  # comments and blank lines before the next setting belong to that one
            drop.update(range(start, end))
            at = start if at is None else at
    new = yaml.safe_dump({key: settings[key] for key in SETTINGS if settings[key]}, sort_keys=False, allow_unicode=True)
    kept = [line for i, line in enumerate(lines) if i not in drop]
    at = len(kept) if at is None else sum(i not in drop for i in range(at))
    before = "".join(kept[:at])
    if before and not before.endswith("\n"):
        before += "\n"
    return before + (new if any(settings[key] for key in SETTINGS) else "") + "".join(kept[at:])


def person(name: str) -> str:
    name = name.strip()
    if not name or len(name) > MAX_NAME or not name.isprintable():
        raise ValueError(f"a name is needed, at most {MAX_NAME} printable characters")
    return name


class Changes:
    def __init__(self, store: AuditStore, mechanism_id: str, gateway: Path | None = None):
        self.store, self.mechanism_id, self.gateway = store, mechanism_id, gateway

    def all(self) -> list[dict]:
        """Every change with its steps, oldest first. Of two people who act at once, the first one counts."""
        changes = {}
        for record in self.store.query(AuditFilter(kind="events", subject=SUBJECT)):
            step = {"time": record.timestamp, **{k: record.payload.get(k) for k in ("action", "by", "reason")}}
            if step["action"] == "PROPOSED":
                changes[record.id] = {"id": record.id, "state": "PROPOSED", "steps": [step],
                                      **{k: record.payload[k] for k in ("policy", "before", "after", "report")}}
            elif (change := changes.get(record.payload["change"])) and change["state"] in FROM[step["action"]]:
                change["state"] = step["action"]
                change["steps"].append(step)
        return list(changes.values())

    def get(self, number: int) -> dict:
        for change in self.all():
            if change["id"] == number:
                return change
        raise ValueError(f"there is no change {number}")

    def current(self) -> dict:
        if self.gateway is None:
            raise ValueError("no gateway.yaml was given")
        return read_settings(self.gateway.read_text(encoding="utf-8"))

    def propose(self, policy: Policy, report: dict, by: str) -> int:
        """`report`: what `policy_sim.evaluate` says about the policy. It stays with the change."""
        by, before, after = person(by), self.current(), policy.settings()
        if before == after:
            raise ValueError("nothing would change")
        return self.store.record_event(self.mechanism_id, SUBJECT, {
            "action": "PROPOSED", "by": by, "reason": None, "policy": policy.name, "before": before, "after": after,
            "report": report})

    def step(self, number: int, action: str, by: str, reason: str | None = None) -> tuple[dict, str, str | None]:
        """Check that this step may follow, without recording it."""
        change, by, reason = self.get(number), person(by), (reason or "").strip() or None
        if change["state"] not in FROM[action]:
            raise ValueError(f"change {number} is {change['state']}, so it cannot become {action}")
        if reason and len(reason) > MAX_REASON:
            raise ValueError(f"the reason may have at most {MAX_REASON} characters")
        return change, by, reason

    def record(self, number: int, action: str, by: str, reason: str | None) -> None:
        self.store.record_event(self.mechanism_id, SUBJECT, {"action": action, "change": number, "by": by, "reason": reason})

    def approve(self, number: int, by: str, reason: str | None = None) -> None:
        change, by, reason = self.step(number, "APPROVED", by, reason)
        if by.casefold() == change["steps"][0]["by"].casefold():
            raise ValueError("someone else than the proposer must approve a change")
        if change["report"]["verdict"] != PASS and not reason:
            raise ValueError(f"the simulation says {change['report']['verdict']}: approving it needs a reason")
        self.record(number, "APPROVED", by, reason)

    def reject(self, number: int, by: str, reason: str | None = None) -> None:
        _, by, reason = self.step(number, "REJECTED", by, reason)
        self.record(number, "REJECTED", by, reason)

    def apply(self, number: int, by: str, reason: str | None = None) -> None:
        change, by, reason = self.step(number, "APPLIED", by, reason)
        self.write(change["before"], change["after"])
        self.record(number, "APPLIED", by, reason)

    def roll_back(self, number: int, by: str, reason: str | None = None) -> None:
        change, by, reason = self.step(number, "ROLLED_BACK", by, reason)
        self.write(change["after"], change["before"])
        self.record(number, "ROLLED_BACK", by, reason)

    def write(self, old: dict, new: dict) -> None:
        """Replace the settings in one move, after the Gateway's own loader has accepted the new file."""
        current = self.current()
        if current == new:
            return  # written before, but the step was not recorded
        if current != old:
            raise ValueError("the policy in gateway.yaml has changed since: make a new proposal")
        path = self.gateway.resolve()  # through a symlink, so that the link stays one
        text = path.read_text(encoding="utf-8")
        changed = with_settings(text, new)
        same = [{k: v for k, v in yaml.load(t, Loader=GatewayConfigLoader).items() if k not in SETTINGS} for t in (text, changed)]
        if read_settings(changed) != new or same[0] != same[1]:
            raise ValueError("gateway.yaml could not be rewritten safely: edit it by hand")
        handle, name = tempfile.mkstemp(dir=path.parent, prefix=".gateway-", suffix=".yaml")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as file:
                file.write(changed)
                file.flush()
                os.fsync(file.fileno())
            shutil.copymode(path, name)
            owner = path.stat()
            if hasattr(os, "chown") and (owner.st_uid, owner.st_gid) != (os.geteuid(), os.getegid()):
                os.chown(name, owner.st_uid, owner.st_gid)
            load_config(name)
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)
