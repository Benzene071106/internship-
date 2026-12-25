"""Recovery steps that a machine may take, and the approval that each one needs. See docs/remediation.md.

    PROPOSED -> APPROVED -> RUNNING -> DONE | UNDONE | FAILED | LOST
            \\-> DECLINED | EXPIRED

The notifier only keeps the state. It never runs a command: `python -m incidents.runner` does, on the host where the
command works, with its own copy of the same catalog. An approval holds for the exact commands that were shown.
A remedy with `changes: false` only looks, so it needs no approval and runs by itself when one of its alerts opens.
"""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import re

import yaml

FIELDS = {"what": str, "changes": bool, "alerts": list, "params": dict, "run": list, "check": list, "undo": list,
          "check_seconds": int, "timeout_seconds": int, "valid_minutes": int, "approvals": int}
PLACE = re.compile(r"\{(\w+)\}")
GIVEN = ("incident", "approver", "group")  # Filled in by the notifier.
OPEN = ("PROPOSED", "APPROVED", "RUNNING")
MAX_OUTPUT, MAX_REMEDIES = 2000, 50


def _commands(value):
    return isinstance(value, list) and value and all(
        isinstance(argv, list) and argv and all(isinstance(part, str) and part for part in argv) for argv in value)


def read_catalog(path):
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except yaml.YAMLError:
        raise ValueError("the remedy catalog is not valid YAML") from None
    if not isinstance(data, dict) or not data:
        raise ValueError("the remedy catalog must map names to remedies")
    catalog = {}
    for name, item in data.items():
        def wrong(why):
            return ValueError(f"remedy {name!r}: {why}")
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9-]+", name) or not isinstance(item, dict):
            raise wrong("a name has only a-z, 0-9 and -, and its value is a mapping")
        for key, value in item.items():
            if key not in FIELDS or type(value) is not FIELDS[key]:
                raise wrong(f"{key} is unknown or has the wrong type")
        if not item.get("what") or type(item.get("changes")) is not bool:
            raise wrong("say in `what` what it does, and in `changes` whether it changes anything")
        item = {"alerts": [], "params": {}, "undo": [], "check": [], "check_seconds": 60, "timeout_seconds": 60,
                "valid_minutes": 30, "approvals": 1, **item}
        if min(item[key] for key in ("check_seconds", "timeout_seconds", "valid_minutes", "approvals")) < 1:
            raise wrong("times and approvals must be at least 1")
        if not _commands(item.get("run")) or (item["undo"] and not _commands(item["undo"])) or (
                item["check"] and not _commands([item["check"]])):
            raise wrong("run and undo are lists of commands, check is one command, and a command is a list of texts")
        try:
            {re.compile(pattern) for pattern in item["params"].values()}
        except (re.error, TypeError):
            raise wrong("every parameter needs a regular expression") from None
        if set(item["params"]) & set(GIVEN):
            raise wrong(f"{', '.join(GIVEN)} are filled in by the notifier")
        used = {place for argv in (*item["run"], *item["undo"], item["check"]) for part in argv for place in PLACE.findall(part)}
        if unknown := used - set(item["params"]) - set(GIVEN):
            raise wrong(f"no parameter {sorted(unknown)[0]!r}")
        if not item["changes"] and (item["undo"] or item["params"] or "approver" in used):
            raise wrong("one that changes nothing has no undo, no parameters and no approver")
        catalog[name] = item
    return catalog


def check_params(item, params):
    if not isinstance(params, dict) or set(params) != set(item["params"]):
        raise ValueError(f"give exactly these parameters: {', '.join(item['params']) or 'none'}")
    for name, pattern in item["params"].items():
        # A value that starts with - could be read as an option.
        if not isinstance(params[name], str) or params[name].startswith("-") or not re.fullmatch(pattern, params[name]):
            raise ValueError(f"{name} must match {pattern}")
    return params


def digest(item, params):
    """What an approval stands for. The two copies of the catalog must agree on it."""
    return sha256(json.dumps([item, params], sort_keys=True).encode()).hexdigest()


def fill(argv, values):
    return [PLACE.sub(lambda match: values[match[1]], part) for part in argv]


def limit_s(item):
    """The longest that a run can take. After that a runner that has not reported is lost."""
    return item["timeout_seconds"] * (len(item["run"]) + len(item["undo"])) + item["check_seconds"] + 2 * item["timeout_seconds"] + 60


class Remedies:
    """The remedies of all incidents. Every step returns the entry, or raises ValueError with one line for the person."""

    def __init__(self, book, catalog):
        self.book, self.catalog = book, catalog

    def note(self, incident, entry, event, who):
        incident.timeline.append(dict(event=f"remedy {entry['id']} {entry['name']} {event}", ts=self.book.clock(), who=who))
        self.book.save(incident)
        return entry

    def entry(self, key, number):
        incident = self.book.lookup(key)
        for entry in incident.remedies:
            if entry["id"] == number:
                return incident, entry
        raise ValueError(f"this incident has no remedy {number}")

    def propose(self, key, name, params, who, note=""):
        incident = self.book.lookup(key)
        item = self.catalog.get(name)
        if item is None:
            raise ValueError(f"no such remedy; there are {', '.join(sorted(self.catalog))}")
        if incident.status != "open":
            raise ValueError("the incident is resolved")
        if item["alerts"] and incident.alertname not in item["alerts"]:
            raise ValueError(f"{name} is not meant for {incident.alertname}")
        params = check_params(item, params)
        if any(entry["name"] == name and entry["params"] == params and entry["state"] in OPEN for entry in incident.remedies):
            raise ValueError("it is already proposed")
        if len(incident.remedies) >= MAX_REMEDIES:
            raise ValueError("this incident has too many remedies")
        now = self.book.clock()
        entry = {"id": len(incident.remedies) + 1, "name": name, "what": item["what"], "changes": item["changes"], "params": params,
                 "note": note[:MAX_OUTPUT], "digest": digest(item, params), "by": who, "approvals": [], "needs": item["approvals"],
                 "state": "PROPOSED" if item["changes"] else "APPROVED", "ts": now, "until": now + 60 * item["valid_minutes"], "output": "",
                 # What will run, with only the approver still open. This is what a person approves.
                 "commands": {part: [fill(argv, {**params, "incident": incident.id, "group": incident.group, "approver": "{approver}"})
                                     for argv in (item[part] if part != "check" else [item["check"]] if item["check"] else [])]
                              for part in ("run", "check", "undo")}}
        incident.remedies.append(entry)
        return self.note(incident, entry, "proposed" if item["changes"] else "started by the runbook", who)

    def for_alert(self, incident):
        """What the catalog has for an incident that has just opened. Return the entries that wait for an approval."""
        entries = [self.propose(incident.id, name, {}, "runbook") for name, item in self.catalog.items()
                   if incident.alertname in item["alerts"] and not item["params"]]
        return [entry for entry in entries if entry["changes"]]

    def approve(self, key, number, who):
        incident, entry = self.entry(key, number)
        self.expire(incident)
        if entry["state"] != "PROPOSED" or incident.status != "open":
            raise ValueError(f"remedy {number} is {entry['state']}" if incident.status == "open" else "the incident is resolved")
        if who.casefold() in {name.casefold() for name in (entry["by"], *entry["approvals"])}:
            raise ValueError("someone else must approve it")
        entry["approvals"].append(who)
        if len(entry["approvals"]) >= entry["needs"]:
            entry["state"] = "APPROVED"
            entry["until"] = self.book.clock() + 60 * self.catalog[entry["name"]]["valid_minutes"] if entry["name"] in self.catalog else 0
        return self.note(incident, entry, "approved", who)

    def decline(self, key, number, who):
        incident, entry = self.entry(key, number)
        if entry["state"] not in ("PROPOSED", "APPROVED"):
            raise ValueError(f"remedy {number} is {entry['state']}")
        entry["state"] = "DECLINED"
        return self.note(incident, entry, "declined", who)

    def waiting(self):
        """What a runner may start now. One change at a time over all incidents, so that two cannot hide each other's effect."""
        busy = any(entry["state"] == "RUNNING" and entry["changes"] for incident in self.book.by_id.values() for entry in incident.remedies)
        found = []
        for incident in self.book.open_incidents():
            self.expire(incident)
            found += [{"incident": incident.id, "group": incident.group, **entry} for entry in incident.remedies
                      if entry["state"] == "APPROVED" and not (busy and entry["changes"])]
        return sorted(found, key=lambda entry: (entry["changes"], entry["ts"]))

    def start(self, key, number, who):
        incident, entry = self.entry(key, number)
        if not any(row["incident"] == incident.id and row["id"] == number for row in self.waiting()):
            raise ValueError(f"remedy {number} may not start: it is {entry['state']}, the incident is {incident.status}, "
                             "or another change is running")
        item = self.catalog.get(entry["name"])
        if item is None or digest(item, entry["params"]) != entry["digest"]:
            raise ValueError("the catalog has changed since it was approved")
        entry["state"], entry["until"] = "RUNNING", self.book.clock() + limit_s(item)
        return self.note(incident, entry, "started", who)

    def finish(self, key, number, who, state, output):
        incident, entry = self.entry(key, number)
        if entry["state"] == state and entry["output"] == output[:MAX_OUTPUT]:
            return None  # The runner did not hear the first answer.
        if state not in ("DONE", "UNDONE", "FAILED") or entry["state"] not in ("RUNNING", "LOST"):
            raise ValueError(f"remedy {number} is {entry['state']}")
        entry["state"], entry["output"], entry["ended"] = state, output[:MAX_OUTPUT], self.book.clock()
        return self.note(incident, entry, {"DONE": "done", "UNDONE": "did not help and was undone", "FAILED": "FAILED"}[state], who)

    def expire(self, incident):
        """Close what waited too long. Return the runs whose runner never reported."""
        lost, now = [], self.book.clock()
        for entry in incident.remedies:
            if entry["state"] not in OPEN or now < entry["until"]:
                continue
            if entry["state"] == "RUNNING":
                entry["state"], entry["ended"] = "LOST", now
                lost.append(self.note(incident, entry, "LOST: the runner did not report, so check by hand what it did", "deadline"))
            else:
                entry["state"] = "EXPIRED"
                self.note(incident, entry, "expired", "deadline")
        return lost
