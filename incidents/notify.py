"""Turn Alertmanager webhooks into incident messages.

Alertmanager (monitoring/alertmanager.yml) posts alert groups to
http://127.0.0.1:8010/alerts. This service groups alerts into incidents, keyed
by (alertname, user group), and sends a message when an incident opens,
escalates in severity, is still open after the reminder interval, or resolves.

Channels: email (SMTP, standard library), webhook (Slack, Discord, Microsoft
Teams or a plain JSON receiver), Jira and a JSONL file. Secrets come from environment
variables named in the config, never from the config file itself. An on-call
calendar (incidents/oncall.py) decides whose channels a page goes to.

The receiver answers Alertmanager once the incident is stored; sending happens in the background
with a timeout and bounded retries, so a slow or failing channel never blocks
or crashes alert intake. Runs out of band: it never touches the request path.
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from email.message import EmailMessage
import json
from pathlib import Path

from audit.secrets import read_secret, secret_file
from audit.trail import AuditTrail, where
from gateway.auth import bearer
from gateway.oidc import Oidc, OidcError, looks_like_jwt, person
from incidents.auth import Keys
from incidents.jira import JiraChannel
from incidents.oncall import OnCall
from incidents.remedies import Remedies, read_catalog
from incidents.shared import Replaced, SharedIncidentStore
from incidents.store import IncidentStore
import smtplib
import sys
import time
from uuid import uuid4

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, CONTENT_TYPE_LATEST, generate_latest

import yaml

SEVERITY_RANK = {"info": 0, "ticket": 1, "warning": 1, "page": 2, "critical": 3}
IGNORED_ALERTS = {"Watchdog"}
PAGES = ("page", "critical")
SILENCE_POLL_S = 30
CHANGE_WINDOW_S = 1800  # A change this long before an incident is worth a look.
RETRY_S = 60            # For a channel that did not take a message.
RELEASE_S = 120         # Alerts of one fault do not resolve in the same moment.

# With `link_causes`: these alerts explain those. All of them are symptoms that the first one always brings along.
SLOW = {"GatewayTTFTSlow", "GatewayTTFTBurn", "GatewayITLSlow", "VLLMTTFTp95High"}
FAILING = {"GatewayServerErrors", "GatewayErrorsOverBudget", "GatewayStalled", "SyntheticProbeFailing"}
CAUSES = {
    "DGXHostDown": SLOW | FAILING | {"GatewayDown", "VLLMStalled", "GPUUnreadable", "GatewayReplicaDown", "ScrapeTargetDown"},
    "GatewayDown": SLOW | FAILING | {"ScrapeTargetDown"},
    "GPUHardwareError": SLOW | FAILING | {"VLLMStalled", "GatewayReplicaDown", "GPUUnreadable"},
    "GPUUnreadable": SLOW | FAILING | {"VLLMStalled", "GatewayReplicaDown"},
    "VLLMStalled": SLOW | FAILING | {"RequestQueueBuilding"},
}


def _rank(severity):
    return SEVERITY_RANK.get(str(severity or "").lower(), 1)


@dataclass
class Incident:
    key: tuple
    alertname: str
    group: str
    severity: str
    opened_at: float
    last_seen: float
    summary: str = ""
    fingerprints: set = field(default_factory=set)
    status: str = "open"
    last_notified: float = 0.0
    resolved_at: float | None = None

    id: str = field(default_factory=lambda: uuid4().hex)
    acked_at: float | None = None
    assignee: str | None = None
    runbook_url: str = ""
    overdue: bool = False
    timeline: list = field(default_factory=list)
    seen_alerts: set = field(default_factory=set)
    also_affects: list = field(default_factory=list)  # Groups that joined after the first one.

    step: int = 0               # How many steps of the on-call calendar have been paged.
    paged_at: float | None = None  # The acknowledgement deadlines count from here.
    paged: list = field(default_factory=list)  # The people whose own channels hear about it.
    cause: str | None = None    # The incident that explains this one.
    held: bool = False          # Its page waits, because the page of its cause has rung.
    ticket: str = ""            # In Jira.
    unsent: dict = field(default_factory=dict)  # Channel -> the last event that it has not taken. "*": not tried yet.
    remedies: list = field(default_factory=list)

    @property
    def groups(self):
        return [self.group, *self.also_affects]

    def as_row(self):
        return {**asdict(self), "fingerprints": sorted(self.fingerprints), "seen_alerts": sorted(self.seen_alerts)}

    @classmethod
    def from_row(cls, row):
        known = {item.name for item in fields(cls)}  # A newer version may have written more. Its incidents still count.
        row = {name: value for name, value in row.items() if name in known}
        return cls(**{**row, "key": tuple(row["key"]), "fingerprints": set(row["fingerprints"]),
                      "seen_alerts": set(row["seen_alerts"])})

    def as_dict(self):
        return {"id": self.id, "acked_at": self.acked_at, "assignee": self.assignee,
                "runbook_url": self.runbook_url, "timeline": self.timeline, "alertname": self.alertname, "group": self.group, "groups": self.groups, "severity": self.severity,
                "status": self.status, "opened_at": _iso(self.opened_at),
                "resolved_at": _iso(self.resolved_at) if self.resolved_at else None,
                "alerts": len(self.fingerprints), "summary": self.summary, "paged": self.paged, "ticket": self.ticket,
                "cause": self.cause, "held": self.held, "remedies": self.remedies}


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class IncidentBook:
    """Pure incident state machine; the clock is injectable for tests."""

    def __init__(self, reminder_s=3600.0, clock=time.time, *, escalate_after_s=300, postmortems=None, state=None, join_s=600, keep_days=None, database_url=None,
                 oncall=None, causes=None, link_s=900, catalog=None):
        self.reminder_s = reminder_s
        self.clock = clock
        self.incidents: dict[tuple, Incident] = {}
        self.by_id = {}
        self.escalate_after_s = escalate_after_s
        self.join_s = join_s
        self.oncall, self.causes, self.link_s = oncall, causes or {}, link_s
        self.remedies = Remedies(self, catalog or {})
        self.keep_days, self.pruned = keep_days, None
        self.changes = {}  # Fingerprint -> the last change it reported. Memory only.
        self.postmortems = Path(postmortems) if postmortems is not None else None
        self.registry = CollectorRegistry()
        self.mtta = Histogram("incident_mtta_seconds", "Time from opening to first acknowledgement",
                              registry=self.registry)
        self.mttr = Histogram("incident_mttr_seconds", "Time from opening to resolution", registry=self.registry)
        self.postmortem_failures = Counter("incident_postmortem_failures_total", "Postmortem drafts that could not be written",
                                           registry=self.registry)
        Gauge("incidents_open", "Number of open incidents", registry=self.registry).set_function(
            lambda: len(self.open_incidents()))
        self.store = None
        if database_url:
            self.store = SharedIncidentStore(database_url, self.registry)
        elif state is not None:
            self.store = IncidentStore(state, self.registry)
        self.restore(self.store.load() if self.store else ())

    def restore(self, rows):
        """Add stored incidents. What is already in memory is newer."""
        newer, self.incidents, stored = self.incidents, {}, {}
        for row in rows:
            # Rows are oldest first, so the newest incident for each key wins. A resolved one is kept as well:
            # its alert may still be firing, and that must not open a second incident.
            try:
                incident = Incident.from_row(row)
            except (TypeError, KeyError, ValueError) as error:  # A row from an incompatible version.
                self.store.failed("read", error)
                continue
            stored[incident.id] = incident  # Older ones stay reachable by ID, for their postmortem.
            for group in incident.groups:
                self.incidents[incident.alertname, group] = incident
        self.incidents.update(newer)
        self.by_id = {**stored, **self.by_id}

    def save(self, *incidents):
        if self.store:
            self.store.save([incident.as_row() for incident in incidents])

    def prune(self):
        """Once an hour, delete what was resolved more than keep_days ago."""
        now = self.clock()
        if self.keep_days is None or (self.pruned is not None and now - self.pruned < 3600):
            return
        self.pruned, before = now, now - self.keep_days * 86400
        # A resolved incident whose alert still fires is needed, or the alert would open a second one.
        current = {incident.id for incident in self.incidents.values()}
        self.by_id = {key: incident for key, incident in self.by_id.items() if incident.status == "open"
                      or (incident.fingerprints and key in current) or incident.resolved_at >= before}
        self.incidents = {key: incident for key, incident in self.incidents.items() if incident.id in self.by_id}
        if self.store:
            self.store.delete(before, set(self.by_id))
        try:
            for note in self.postmortems.glob("*.md") if self.postmortems is not None else ():
                if note.stem not in self.by_id and note.stat().st_mtime < before:
                    note.unlink()
        except OSError as error:
            print(f"notify: old postmortems were not deleted ({type(error).__name__})", file=sys.stderr, flush=True)

    def lookup(self, key):
        return self.by_id[key] if isinstance(key, str) else self.incidents[key]

    def ack(self, key, who):
        incident = self.lookup(key)
        if incident.status == "open" and incident.acked_at is None:
            now = self.clock()
            incident.acked_at = now
            self.mtta.observe(max(0, now - incident.opened_at))
            incident.timeline.append(dict(event="acked", ts=now, who=who))
            self.save(incident)
            for effect in self.open_incidents():  # Whoever has the cause has its symptoms too.
                if effect.cause == incident.id:
                    self.ack(effect.id, who)
        return incident

    def assign(self, key, who):
        incident = self.lookup(key)
        if incident.status == "open" and incident.assignee != who:
            incident.assignee = who
            if self.oncall and who in self.oncall.current().people and who not in incident.paged:
                incident.paged.append(who)
            incident.timeline.append(dict(event="assigned", ts=self.clock(), who=who))
            self.save(incident)
        return incident

    def resolve(self, key, who, note):
        incident = self.lookup(key)
        if incident.status == "resolved":
            return None
        now = self.clock()
        timeline = [*incident.timeline, dict(event="resolved", ts=now, who=who)]
        incident.timeline = timeline
        incident.status, incident.resolved_at, incident.unsent = "resolved", now, {"*": "resolved"}
        if self.postmortems is not None:
            target = self.postmortems / f"{incident.id}.md"
            temporary = target.with_suffix(".tmp")
            try:
                self.postmortems.mkdir(parents=True, exist_ok=True)
                temporary.write_text(postmortem(incident, note), encoding="utf-8")
                temporary.replace(target)
            except OSError as error:  # A full disk must not keep an incident open.
                self.postmortem_failures.inc()
                print(f"notify: postmortem of {incident.id} was not written ({type(error).__name__})", file=sys.stderr, flush=True)
        self.mttr.observe(max(0, now - incident.opened_at))
        self.save(incident)
        return ("resolved", incident)

    def page(self, incident, now):
        """The page goes out now. Name the people of the first step."""
        incident.paged_at, incident.step, incident.held = now, 1, False
        self.call(incident, 0, now)

    def call(self, incident, step, now):
        if self.oncall:
            incident.paged += [who for who in self.oncall.current().who(step, now) if who not in incident.paged]

    def link(self, incident, now):
        """Connect a new incident with an open one that explains it, and the open ones that it explains."""
        if not self.causes:
            return
        opened = [other for other in self.open_incidents() if other is not incident and now - other.opened_at < self.link_s]
        cause = next((other for other in opened if incident.alertname in self.causes.get(other.alertname, ())
                      and other.severity in PAGES and not other.held), None)
        if cause:
            incident.cause, incident.held = cause.id, incident.severity in PAGES
            cause.timeline.append(dict(event=f"explains {incident.alertname} ({incident.id})", ts=now, who="notifier"))
            incident.timeline.append(dict(event=f"explained by {cause.alertname} ({cause.id})", ts=now, who="notifier"))
            self.save(cause)
        for other in opened if not cause else ():
            if other.cause is None and other.alertname in self.causes.get(incident.alertname, ()):
                other.cause = incident.id
                other.timeline.append(dict(event=f"explained by {incident.alertname} ({incident.id})", ts=now, who="notifier"))
                self.save(other)

    def release_due(self):
        """Page for what is still wrong after its cause has gone, so that a second fault cannot stay hidden."""
        events, now = [], self.clock()
        for incident in self.open_incidents():
            cause = self.by_id.get(incident.cause)
            if incident.held and (cause is None or cause.status == "resolved" and now - cause.resolved_at >= RELEASE_S):
                self.page(incident, now)
                incident.acked_at, incident.unsent = None, {"*": "opened"}
                incident.timeline.append(dict(event="paged: its cause is gone and it is still open", ts=now, who="notifier"))
                events.append(("opened", incident))
        self.save(*(incident for _, incident in events))
        return events

    def escalate_due(self):
        now = self.clock()
        events = []
        for incident in self.open_incidents():
            # Only pages. A ticket may wait until the next working day.
            if incident.severity not in PAGES or incident.acked_at is not None or incident.held:
                continue
            since = incident.opened_at if incident.paged_at is None else incident.paged_at
            if self.oncall:
                schedule, step = self.oncall.current(), max(1, incident.step)
                if now < schedule.due(step, since):
                    continue
                while now >= schedule.due(step + 1, since):  # After an outage of the notifier: one message, not one for each step.
                    self.call(incident, step, now)
                    step += 1
                self.call(incident, step, now)
                incident.step = step + 1
            elif incident.overdue or now - since < self.escalate_after_s:
                continue
            incident.overdue, incident.last_notified, incident.unsent = True, now, {"*": "escalated"}
            incident.timeline.append(dict(event="escalated", ts=now, who="ack deadline"))
            events.append(("escalated", incident))
        self.save(*(incident for _, incident in events))
        return events

    def lost_remedies(self):
        return [("remedy lost", incident) for incident in list(self.by_id.values()) for _ in self.remedies.expire(incident)]

    def review(self, key, who, note):
        """The postmortem is written. The note says where."""
        incident = self.lookup(key)
        if incident.status != "resolved" or not note.strip():
            raise ValueError("resolve the incident first, and give the place of the postmortem as the note")
        incident.timeline.append(dict(event=f"reviewed: {note.strip()[:500]}", ts=self.clock(), who=who))
        self.save(incident)
        return incident

    def ingest(self, payload):
        """Apply one Alertmanager webhook payload; return (event, incident) pairs to notify."""
        now = self.clock()
        events, touched = [], {}
        alerts = payload.get("alerts") if isinstance(payload, dict) else None
        for alert in alerts if isinstance(alerts, list) else []:
            # One malformed alert must not drop the rest of the batch.
            if not isinstance(alert, dict):
                continue
            labels = alert.get("labels") if isinstance(alert.get("labels"), dict) else {}
            annotations = alert.get("annotations") if isinstance(alert.get("annotations"), dict) else {}
            name = labels.get("alertname", "unknown")
            if name in IGNORED_ALERTS:
                continue
            key = (name, labels.get("group", "-"))
            fingerprint = alert.get("fingerprint") or json.dumps(labels, sort_keys=True)
            severity = labels.get("severity", "warning")
            summary = str(annotations.get("summary", ""))
            if labels.get("kind") == "change":  # A restart or a new configuration. It is a clue, not an incident.
                touched.update(self.changed(fingerprint, summary or name, alert.get("status") == "firing", now))
                continue
            incident = self.incidents.get(key)
            if incident:
                touched[incident.id] = incident
            if alert.get("status") == "resolved":
                if incident:
                    incident.fingerprints.discard(fingerprint)
                    incident.last_seen = now
                    if not incident.fingerprints and incident.status == "open":
                        events.append(self.resolve(incident.id, "Alertmanager", "All tracked alerts resolved."))
                continue
            if incident and incident.status == "resolved" and fingerprint in incident.fingerprints:
                continue
            if incident is None or incident.status == "resolved":
                # One fault often hits every tenant at once. A group that starts to fail soon after the first joins its
                # incident. Later ones open their own, so that a second fault is never hidden by the first.
                first = next((open_one for open_one in self.open_incidents()
                              if open_one.alertname == name and now - open_one.opened_at < self.join_s), None)
                if first:
                    self.incidents[key] = incident = first
                    if key[1] not in first.groups:
                        first.also_affects.append(key[1])
                    first.timeline.append(dict(event=f"also affects {key[1]}", ts=now, who="Alertmanager"))
            if incident is None or incident.status == "resolved":
                incident = Incident(key, name, key[1], severity, now, now, summary, {fingerprint}, last_notified=now)
                self.incidents[key] = incident
                self.by_id[incident.id] = touched[incident.id] = incident
                incident.timeline.extend(dict(event=f"change: {change['text']}", ts=change["ts"], who="Alertmanager")
                                         for change in self.changes.values() if now - change["ts"] <= CHANGE_WINDOW_S)
                incident.timeline.sort(key=lambda entry: entry["ts"])
                incident.timeline.append(dict(event="opened", ts=now, who="Alertmanager"))
                incident.seen_alerts.add(fingerprint)
                incident.runbook_url = str(annotations.get("runbook_url", ""))
                self.link(incident, now)
                if not incident.held:
                    self.page(incident, now)
                self.remedies.for_alert(incident)
                events.append(("opened", incident))
                continue
            touched[incident.id] = incident
            incident.fingerprints.add(fingerprint)
            incident.seen_alerts.add(fingerprint)
            incident.last_seen = now
            incident.summary = summary or incident.summary
            if _rank(severity) > _rank(incident.severity):
                if severity in PAGES and incident.severity not in PAGES:
                    self.page(incident, now)
                incident.severity = severity
                incident.timeline.append(dict(event="escalated", ts=now, who="severity change"))
                events.append(("escalated", incident))
            elif now - incident.last_notified >= self.reminder_s:
                events.append(("still open", incident))
        for event, incident in events:
            incident.last_notified, incident.unsent = now, {"*": event}
        self.save(*touched.values())
        return events

    def changed(self, fingerprint, text, firing, now):
        """Remember a change once, and add it to the open incidents. Return those, by ID."""
        known = self.changes.get(fingerprint)
        if known and known["firing"]:  # Alertmanager repeats a firing alert.
            known["firing"] = firing
            return {}
        if not firing:
            return {}
        self.changes = {key: change for key, change in self.changes.items() if change["firing"] or now - change["ts"] <= CHANGE_WINDOW_S}
        self.changes[fingerprint] = {"text": text, "ts": now, "firing": True}
        for incident in self.open_incidents():
            incident.timeline.append(dict(event=f"change: {text}", ts=now, who="Alertmanager"))
        return {incident.id: incident for incident in self.open_incidents()}

    def open_incidents(self):
        return [i for i in {i.id: i for i in self.incidents.values()}.values() if i.status == "open"]


def postmortem(incident, note=""):
    """A draft in Markdown: what the machine knows, and the questions that only a person can answer."""
    def table(rows):
        return [" | ".join(("", *(str(cell).replace("|", "&#124;").replace("\n", " ") for cell in row), "")).strip() for row in rows]

    def after(ts):
        return "-" if ts is None else f"{(ts - incident.opened_at) / 60:.1f} min"
    lines = [f"# Incident {incident.id}", "", f"{incident.alertname} ({incident.severity}), {', '.join(incident.groups)}", "",
             *table([("Opened", "Acknowledged after", "Resolved after", "People paged", "Ticket"), ("---",) * 5,
                     (_iso(incident.opened_at), after(incident.acked_at), after(incident.resolved_at),
                      ", ".join(incident.paged) or "-", incident.ticket or "-")]),
             "", "## Timeline", "", *(f"- {_iso(e['ts'])} {e['event']} ({e['who']})" for e in incident.timeline),
             "", "## Alerts", "", f"- {incident.alertname} ({', '.join(incident.groups)})",
             *(f"- {fp}" for fp in sorted(incident.seen_alerts)),
             "", "## Summary", "", incident.summary or "No summary supplied.",
             "", "## Resolver note", "", note or "No resolver note supplied."]
    if incident.remedies:
        lines += ["", "## Remedies", ""]
        for entry in incident.remedies:
            lines += [f"- {entry['name']}: {entry['state']}, proposed by {entry['by']}, approved by {', '.join(entry['approvals']) or '-'}",
                      *(f"      {line}" for line in entry["output"].splitlines())]
    lines += ["", "## To be written by a person", "", "- Effect on each tenant's SLO:", "- Cause, and how we know:",
              "- What made it worse or slowed us down:", "", "| Action | Owner | Due |", "|---|---|---|", "| | | |", ""]
    return "\n".join(lines)


TAGS = {"opened": "INCIDENT OPEN", "escalated": "INCIDENT ESCALATED", "still open": "INCIDENT STILL OPEN", "resolved": "RESOLVED",
        "remedy proposed": "APPROVAL NEEDED", "remedy finished": "REMEDY FINISHED", "diagnosis": "DIAGNOSIS", "remedy lost": "REMEDY LOST"}


def render(event, incident, dashboard_url=""):
    tag = TAGS[event]
    lines = [f"[{tag}] {incident.alertname} ({incident.severity})",
             f"{'Groups' if incident.also_affects else 'Group'}: {', '.join(incident.groups)}",
             f"Since: {_iso(incident.opened_at)}"]
    if incident.resolved_at:
        minutes = (incident.resolved_at - incident.opened_at) / 60
        lines.append(f"Resolved: {_iso(incident.resolved_at)} after {minutes:.1f} min")
    if incident.summary:
        lines.append(f"Summary: {incident.summary}")
    changes = [entry for entry in incident.timeline if entry["event"].startswith("change: ")]
    if changes and event == "opened":
        lines.append("Shortly before:")
        lines.extend(f"- {_iso(entry['ts'])} {entry['event'].removeprefix('change: ')}" for entry in changes)
    if incident.held:
        lines.append(f"No page: explained by {next((e['event'] for e in incident.timeline if e['event'].startswith('explained by ')), 'another incident').removeprefix('explained by ')}")
    for entry in incident.remedies if event != "resolved" else ():
        if entry["state"] == "PROPOSED":
            lines.append(f"Waits for approval: {entry['id']} {entry['name']}, {entry['what']}")
            lines.extend(f"  $ {' '.join(argv)}" for argv in entry["commands"]["run"])
            lines.extend([f"  {entry['note']}"] if entry["note"] else [])
    if event in ("remedy finished", "remedy lost", "diagnosis"):
        entry = max(incident.remedies, key=lambda e: e.get("ended", 0))
        lines.append(f"{entry['name']}: {entry['state']}")
        lines.extend([entry["output"]] if entry["output"] else [])
    if incident.ticket:
        lines.append(f"Ticket: {incident.ticket}")
    lines.append(f"Incident: {incident.id}")
    if incident.runbook_url:
        lines.append(f"Runbook: {incident.runbook_url}")
    if dashboard_url:
        lines.append(f"Dashboard: {dashboard_url}")
    more = f" and {len(incident.also_affects)} more" if incident.also_affects else ""
    return f"[{tag}] {incident.alertname} - {incident.group}{more}", "\n".join(lines)


class FileChannel:
    def __init__(self, path):
        self.path = Path(path)

    async def send(self, subject, text, incident):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"subject": subject, "text": text, "incident": incident.as_dict(), "notified_at": time.time()}) + "\n")


class WebhookChannel:
    """Slack/Teams take {"text"}, Discord takes {"content"}, ntfy rings a phone, generic gets the incident too."""

    def __init__(self, url_env, style="slack", timeout_s=5.0):
        self.url_env, self.style, self.timeout_s = url_env, style, timeout_s
        secret_file(url_env)

    def body(self, subject, text, incident):
        if self.style == "slack":  # A tenant or a summary must not be able to write <!channel>.
            return {"text": text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")}
        if self.style == "discord":
            return {"content": text[:1900]}
        if self.style == "generic":
            return {"subject": subject, "text": text, "incident": incident.as_dict()}
        if self.style == "ntfy":  # The URL is https://<server>/<topic>. JSON goes to the server's root.
            urgent = incident.status == "open" and rings(incident)
            return {"topic": read_secret(self.url_env).rstrip("/").rpartition("/")[2], "title": subject, "message": text[:3500],
                    "priority": 5 if urgent else 3, **({"click": incident.runbook_url} if incident.runbook_url else {})}
        return {"text": text}

    async def send(self, subject, text, incident):
        import aiohttp

        url = read_secret(self.url_env)
        if not url:
            raise RuntimeError(f"webhook URL env var {self.url_env} is not set")
        target = url.rstrip("/").rpartition("/")[0] + "/" if self.style == "ntfy" else url
        timeout = aiohttp.ClientTimeout(total=self.timeout_s)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(target, json=self.body(subject, text, incident)) as response:
                if response.status >= 300:
                    raise RuntimeError(f"webhook returned HTTP {response.status}")


class EmailChannel:
    def __init__(self, host, port, sender, recipients, user_env="", password_env="",
                 starttls=True, timeout_s=10.0, smtp_factory=smtplib.SMTP):
        self.host, self.port, self.sender = host, int(port), sender
        self.recipients = list(recipients)
        self.user_env, self.password_env = user_env, password_env
        for name in (user_env, password_env):
            if name:
                secret_file(name)
        self.starttls, self.timeout_s, self.smtp_factory = starttls, timeout_s, smtp_factory

    def _send_blocking(self, subject, text):
        message = EmailMessage()
        message["Subject"], message["From"], message["To"] = subject, self.sender, ", ".join(self.recipients)
        message.set_content(text)
        with self.smtp_factory(self.host, self.port, timeout=self.timeout_s) as smtp:
            if self.starttls:
                smtp.starttls()
            user = read_secret(self.user_env) if self.user_env else None
            if user:
                password = read_secret(self.password_env) if self.password_env else None
                smtp.login(user, password or "")
            smtp.send_message(message)

    async def send(self, subject, text, incident):
        await asyncio.to_thread(self._send_blocking, subject, text)


def rings(incident):
    return incident.severity in PAGES and not incident.held


# Which incidents a channel hears about.
WHEN = {"always": lambda incident: True,
        "page": rings,
        "unacknowledged": lambda incident: incident.overdue}


def wants(channel, incident, event):
    person, when = getattr(channel, "person", None), getattr(channel, "when", "always")
    if event == "diagnosis" and when != "always":
        return False  # Worth reading, not worth a second ring.
    return WHEN[when](incident) and (person is None or person in incident.paged)


def build_channels(config):
    channels = []
    for item in config.get("channels") or []:
        kind = item.get("type")
        if kind == "file":
            channel = FileChannel(item["path"])
        elif kind == "webhook":
            channel = WebhookChannel(item["url_env"], item.get("style", "slack"))
        elif kind == "email":
            channel = EmailChannel(item["host"], item.get("port", 587), item["from"], item["to"],
                                   item.get("user_env", ""), item.get("password_env", ""),
                                   item.get("starttls", True))
        elif kind == "jira":
            channel = JiraChannel(item["site"], item["project"], item["token_env"], item.get("user_env", ""),
                                  item.get("issue_type", "Task"), item.get("done_transition", ""))
        else:
            raise ValueError(f"unknown channel type: {kind!r}")
        if (when := item.get("when", "always")) not in WHEN:
            raise ValueError(f"channel 'when' must be one of {', '.join(WHEN)}")
        channel.when, channel.person, channel.label = when, item.get("person"), f"{len(channels) + 1}-{kind}"
        channels.append(channel)
    if not channels:
        raise ValueError("config has no channels")
    return channels


def name_of(channel):
    return getattr(channel, "label", type(channel).__name__)


class Notifier:
    def __init__(self, channels, book=None, dashboard_url="", max_per_minute=10,
                 retries=3, backoff_s=1.0, clock=time.time, log=sys.stderr, retry_s=RETRY_S):
        self.channels, self.book = channels, book or IncidentBook()
        self.dashboard_url, self.max_per_minute = dashboard_url, max_per_minute
        self.retries, self.backoff_s, self.clock, self.log = retries, backoff_s, clock, log
        self.sent_times = {True: [], False: []}  # Pages and other messages, so that tickets cannot use up the pages' allowance.
        self.suppressed = 0
        self.failures = 0
        self.sending, self.tried, self.retry_s = set(), 0.0, retry_s
        self.failed = Counter("incident_delivery_failures_total", "Messages that a channel did not take after all attempts",
                              ("channel",), registry=self.book.registry)
        for channel in channels:
            self.failed.labels(name_of(channel))
        ringing = {name_of(channel) for channel in channels if getattr(channel, "when", "always") != "always"} | {"*"}
        unsent = Gauge("incident_messages_unsent", "Incidents with a message that a channel has not taken yet. rings: channels that only pages go to",
                       ("rings",), registry=self.book.registry)
        for rings_, names in (("yes", ringing.__contains__), ("no", lambda name: name not in ringing)):
            unsent.labels(rings_).set_function(lambda names=names: sum(any(map(names, i.unsent)) for i in self.book.by_id.values()))

    async def _deliver(self, channel, subject, text, incident):
        for attempt in range(1, self.retries + 1):
            try:
                await channel.send(subject, text, incident)
                return True
            except Exception as exc:  # exception messages can include webhook URLs
                print(f"notify: {type(channel).__name__} attempt {attempt} failed ({type(exc).__name__})",
                      file=self.log, flush=True)
                if attempt < self.retries:
                    await asyncio.sleep(self.backoff_s * attempt)
        self.failures += 1
        self.failed.labels(name_of(channel)).inc()
        return False

    def _allow(self, incident):
        now, urgent = self.clock(), rings(incident)
        self.sent_times[urgent] = [t for t in self.sent_times[urgent] if now - t < 60]
        if len(self.sent_times[urgent]) >= self.max_per_minute:
            return False
        self.sent_times[urgent].append(now)
        return True

    async def handle(self, payload):
        return await self.deliver(self.book.ingest(payload))

    def deliver(self, events):
        """Return the work of sending these events to every channel that wants them."""
        return self.send([(event, incident, self.channels) for event, incident in events])

    def retry(self):
        """Send what a crash or a failure left behind: all of it at the start, and then every `retry_s`."""
        now, again, names = self.clock(), [], {name_of(channel): channel for channel in self.channels}
        if now - self.tried >= self.retry_s:
            self.tried = now
            for incident in self.book.by_id.values():
                if incident.unsent and incident.id not in self.sending:
                    by_event = {}
                    for name, event in incident.unsent.items():
                        by_event.setdefault(event, []).extend(self.channels if name == "*" else filter(None, [names.get(name)]))
                    again += [(event, incident, channels) for event, channels in by_event.items()]
        return self.send(again, again=True)

    def send(self, items, again=False):
        """Decide now what to say, so that nothing is sent twice, and return a coroutine that says it."""
        messages = []
        for event, incident, channels in items:
            wanted = [channel for channel in channels if wants(channel, incident, event)]
            if wanted and not self._allow(incident):
                if again:
                    continue  # Next time.
                self.suppressed, wanted = self.suppressed + 1, []  # The next message mentions it.
            text = subject = ""
            if wanted:
                subject, text = render(event, incident, self.dashboard_url)
                if self.suppressed:
                    text += f"\n({self.suppressed} more notifications were rate-limited; see /incidents)"
                    self.suppressed = 0
            left = {name: other for name, other in incident.unsent.items() if (name, other) != ("*", event)}
            # Unless something newer is on its way already.
            incident.unsent = left if "*" in left else {**left, **{name_of(channel): event for channel in wanted}}
            messages.append((event, incident, subject, text, wanted))
            self.sending.add(incident.id)
        return self._send(messages, [(event, incident) for event, incident, _ in items])

    async def _send(self, messages, events):
        async def through(channel):  # A slow channel holds back only its own messages.
            for event, incident, subject, text, wanted in messages:
                if channel in wanted and await self._deliver(channel, subject, text, incident):
                    if incident.unsent.get(name_of(channel)) == event:
                        incident.unsent = {name: other for name, other in incident.unsent.items() if name != name_of(channel)}
                    self.book.save(incident)  # At once: after a crash the phone that has rung stays quiet.
        try:
            await asyncio.gather(*map(through, self.channels))
        finally:
            self.sending -= {message[1].id for message in messages}
        self.book.save(*(message[1] for message in messages))
        return events


def silence_events(known, listed):
    """Compare Alertmanager's silences with the last look. Return their states by ID, and an audit record for each change."""
    states, events = {}, []
    for silence in listed:
        try:
            name, state, matchers = silence["id"], silence["status"]["state"], silence["matchers"]
            text = " ".join(f"{m['name']}{'=' if m.get('isEqual', True) else '!='}{'~' * m['isRegex']}{m['value']}" for m in matchers)
            event = (str(silence["createdBy"])[:100], f"silence_{state}", f"{text[:400]} until {silence['endsAt']}", name)
        except (KeyError, TypeError):
            continue
        states[name] = state
        if state != known.get(name, "expired"):  # One that had already expired at the first look is history.
            events.append(event)
    return states, events


def create_app(notifier, keys=None, oidc=None, alertmanager_url=None):
    """With keys, every route except /healthz and /metrics needs one. Without, callers are trusted."""
    import aiohttp
    from aiohttp import web

    tasks = set()
    shared = notifier.book.store if isinstance(notifier.book.store, SharedIncidentStore) else None
    trail = AuditTrail("notifier", ("missing", "unknown", "scope"), notifier.book.registry)
    trail.configure()

    async def silences(_app):
        async def watch():
            known, down = {}, False
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as client:
                while True:
                    if shared and not shared.active:
                        await asyncio.sleep(1)
                        continue
                    try:
                        async with client.get(alertmanager_url.rstrip("/") + "/api/v2/silences") as reply:
                            reply.raise_for_status()
                            listed = await reply.json()
                        known, events = silence_events(known, listed if isinstance(listed, list) else [])
                        for actor, action, outcome, name in events:
                            await trail.record(actor, action, outcome, request_id=name)
                        down = False
                    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as error:
                        if not down:
                            print(f"notify: silences could not be read ({type(error).__name__})", file=sys.stderr, flush=True)
                        down = True
                    await asyncio.sleep(SILENCE_POLL_S)
        task = asyncio.create_task(watch())
        yield
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def signed_in(request, token):
        """Check a token of the identity provider. Return (name, None) or (None, reason)."""
        try:
            claims = await oidc.decode(token, oidc.audience)
            tenant, roles = oidc.identity(claims)
        except OidcError as error:
            return None, "unknown" if error.reason == "invalid" else "scope"
        # Incidents name every tenant, so a role for one tenant is not enough. Viewers may only look.
        allowed = roles if request.method == "GET" else roles - {"viewer"}
        name = person(claims)
        return (name, None) if tenant == "-" and allowed and name and scope_of(request) == "operator" else (None, "scope")

    def scope_of(request):
        step = request.match_info.get("step")
        return ("alerts" if request.path == "/alerts" else "runner" if request.path == "/remedies" or step in ("start", "finish")
                else "operator")

    def background(work):
        task = asyncio.create_task(work)
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    async def deadlines(_app):
        async def tick():
            while True:
                await asyncio.sleep(min(1, max(0.01, notifier.book.escalate_after_s)))
                book = notifier.book
                if shared and not shared.active:
                    continue
                background(notifier.retry())
                background(notifier.deliver([*book.release_due(), *book.escalate_due(), *book.lost_remedies()]))
                notifier.book.prune()
        task = asyncio.create_task(tick())
        yield
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.gather(*tasks, return_exceptions=True)

    async def take_turns(_app):
        async def turn():
            try:
                await shared.run(notifier.book.restore)
            except Replaced:
                print("notify: another notifier took over, starting again as the one that waits", file=sys.stderr, flush=True)
                asyncio.get_running_loop().call_soon(leave)
        task = asyncio.create_task(turn())
        yield
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    def leave():
        raise web.GracefulExit

    @web.middleware
    async def authenticate(request, handler):
        request["who"] = None
        if shared and not shared.active and request.path not in {"/healthz", "/metrics"}:
            # Alertmanager tries again after a 503. A new connection can reach the active notifier.
            raise web.HTTPServiceUnavailable(headers={"Connection": "close"}, text="waiting to take over\n")
        if keys is not None and request.path not in {"/healthz", "/metrics"}:
            headers = request.headers.getall("Authorization", [])
            token = bearer(headers) if headers else None
            if oidc and token and looks_like_jwt(token):
                name, reason = await signed_in(request, token)
                if reason:
                    keys.rejections.labels(reason).inc()
            else:
                key, reason = keys.check(headers, scope_of(request))
                name = key and key.name
            while keys.reloads:
                change = keys.reloads.pop(0)
                await trail.record("service", "key_reload", "ok" if change else "failed")
                if change:
                    await trail.key_changes(*({key.digest: (key.name, key) for key in found} for found in change))
            if reason:
                await trail.record("anonymous", "auth_rejected", reason, **where(request))
            if reason == "scope":
                raise web.HTTPForbidden()
            if reason:
                raise web.HTTPUnauthorized(headers={"WWW-Authenticate": "Bearer"})
            request["who"] = name
        return await handler(request)

    async def action(request):
        try:
            data = await request.json()
            who = request["who"] or data["who"]  # The key decides who acted, whatever the body says.
            action_name = request.match_info["action"]
            note = data.get("note", "")
            if not isinstance(who, str) or not who.strip() or not isinstance(note, str):
                raise ValueError
        except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
            return web.json_response({"error": "who and note must be strings; who must be nonempty"}, status=400)
        key = request.match_info["id"]
        if key not in notifier.book.by_id:
            raise web.HTTPNotFound()
        if action_name == "resolve":
            event = notifier.book.resolve(key, who, note)
            if event:
                background(notifier.deliver([event]))
        elif action_name == "ack":
            notifier.book.ack(key, who)
        elif action_name == "review":
            try:
                notifier.book.review(key, who, note)
            except ValueError as error:
                return web.json_response({"error": str(error)}, status=409)
        else:
            notifier.book.assign(key, who)
        await trail.record(who[:100], f"incident_{action_name}", "ok", request_id=key, **where(request))
        return web.json_response(notifier.book.by_id[key].as_dict())

    async def remedy(request):
        """Propose a remedy, or take one step with it."""
        key, step, remedies = request.match_info["id"], request.match_info.get("step", "propose"), notifier.book.remedies
        if key not in notifier.book.by_id:
            raise web.HTTPNotFound()
        who, incident, event = request["who"], notifier.book.by_id[key], None
        if who is None:
            return web.json_response({"error": "remedies need keys_file: without keys nobody can tell who approves"}, status=403)
        try:
            data = await request.json() if request.can_read_body else {}
            if not isinstance(data, dict) or not all(isinstance(data.get(name, ""), str) for name in ("name", "note", "state", "output")):
                raise ValueError("expected an object with texts")
            if step == "propose":
                entry = remedies.propose(key, data.get("name", ""), data.get("params", {}), who, data.get("note", ""))
                event = "remedy proposed" if entry["changes"] else None
            else:
                number = int(request.match_info["number"])
                if step == "finish":
                    entry = remedies.finish(key, number, who, data.get("state", ""), data.get("output", ""))
                    event = entry and ("remedy finished" if entry["changes"] else "diagnosis")
                else:
                    entry = getattr(remedies, step)(key, number, who)
        except (ValueError, RecursionError) as error:
            return web.json_response({"error": str(error) if type(error) is ValueError else "invalid JSON"}, status=409)
        if event:
            background(notifier.deliver([(event, incident)]))
        await trail.record(who[:100], f"remedy_{step}", "ok", request_id=key, **where(request))
        return web.json_response(entry or {})

    async def waiting(_request):
        return web.json_response({"waiting": notifier.book.remedies.waiting()})

    async def on_call(_request):
        if not notifier.book.oncall:
            raise web.HTTPNotFound(text="no on-call calendar\n")
        now, schedule = notifier.book.clock(), notifier.book.oncall.current()
        return web.json_response({"on_call": schedule.turn(now), "next": schedule.turn(now + schedule.days * 86400),
                                  "handover": f"{schedule.handover(now).isoformat()} {schedule.zone.key}",
                                  "file_ok": not notifier.book.oncall.broken})

    async def metrics(_request):
        return web.Response(body=generate_latest(notifier.book.registry),
                            headers={"Content-Type": CONTENT_TYPE_LATEST})

    async def alerts(request):
        try:
            payload = await request.json()
        except (ValueError, RecursionError):
            return web.json_response({"error": "invalid JSON"}, status=400)
        if not isinstance(payload, dict) or not isinstance(payload.get("alerts", []), list):
            return web.json_response({"error": "expected an object with an alerts list"}, status=400)
        events = notifier.book.ingest(payload)  # Stored before Alertmanager hears "accepted". It would not send it again for hours.
        background(notifier.deliver(events))
        if shared:
            await shared.flush()
        return web.json_response({"accepted": sum(isinstance(a, dict) for a in payload.get("alerts") or [])})

    async def incidents(request):
        return web.json_response({"open": [i.as_dict() for i in notifier.book.open_incidents()],
                                  "failed_deliveries": notifier.failures})

    async def healthz(request):
        return web.Response(text="ok\n")

    app = web.Application(client_max_size=1 << 20, middlewares=[authenticate])
    app.router.add_post("/alerts", alerts)
    app.router.add_get("/incidents", incidents)
    app.router.add_get("/healthz", healthz)
    app.router.add_post("/incidents/{id}/{action:ack|assign|resolve|review}", action)
    app.router.add_get("/oncall", on_call)
    app.router.add_get("/remedies", waiting)
    app.router.add_post("/incidents/{id}/remedies", remedy)
    app.router.add_post("/incidents/{id}/remedies/{number:[0-9]{1,3}}/{step:approve|decline|start|finish}", remedy)
    app.router.add_get("/metrics", metrics)
    if shared:
        app.cleanup_ctx.append(take_turns)
    app.cleanup_ctx.append(deadlines)
    if alertmanager_url:
        app.cleanup_ctx.append(silences)
    return app


def load_config(path):
    config = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    for item in config.get("channels") or []:
        for secret in ("password", "url", "token"):
            if secret in item:
                raise ValueError(f"put secrets in environment variables, not '{secret}' in the config")
    return config


def make_notifier(config):
    keep_days = config.get("keep_days")
    if keep_days is not None and (type(keep_days) is not int or keep_days < 1):
        raise ValueError("keep_days must be a positive whole number")
    url = None
    if config.get("shared_state"):
        url = read_secret("OPS_DATABASE_URL")
        if not url:
            raise ValueError("shared_state needs OPS_DATABASE_URL or OPS_DATABASE_URL_FILE")
    channels = build_channels(config)
    reachable = {channel.person for channel in channels} - {None}
    oncall = OnCall(config["oncall"], reachable) if config.get("oncall") else None
    if reachable and not oncall:
        raise ValueError("a channel with a person needs an on-call calendar (oncall)")
    if config.get("remedies") and not config.get("keys_file"):
        raise ValueError("remedies need keys_file: without keys nobody can tell who approves")
    return Notifier(channels, IncidentBook(float(config.get("reminder_minutes", 60)) * 60,
                    escalate_after_s=float(config.get("escalate_after_s", 300)),
                    postmortems=config.get("postmortems", "out/postmortems"),
                    state=config.get("state", "out/incidents.sqlite"),
                    oncall=oncall, causes=CAUSES if config.get("link_causes") else None,
                    catalog=read_catalog(config["remedies"]) if config.get("remedies") else None,
                    database_url=url, keep_days=keep_days, join_s=float(config.get("join_minutes", 10)) * 60),
                    config.get("dashboard_url", ""), int(config.get("max_per_minute", 10)), retry_s=float(config.get("retry_seconds", RETRY_S)))


def api_keys(config, host, registry):
    """Load the API keys. Listening beyond this machine without keys has to be asked for with auth: "off"."""
    if config.get("keys_file"):
        return Keys(config["keys_file"], registry)
    if config.get("auth", "required") not in ("off", False) and host not in ("127.0.0.1", "::1", "localhost"):
        raise ValueError('set keys_file, or auth: "off" to accept requests from anyone who can reach this address')
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(description="Send incident messages from Alertmanager webhooks.")
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8010)
    parser.add_argument("--test", action="store_true", help="send one test page to every channel and exit")
    args = parser.parse_args(argv)
    config = load_config(args.config)
    if args.test:
        config["state"] = config["shared_state"] = None  # The test message must not become a stored open incident.
        config["channels"] = [item for item in config.get("channels") or [] if item.get("type") != "jira"]  # Nor a ticket.
    notifier = make_notifier(config)
    if args.test:
        for channel in notifier.channels:
            channel.when, channel.person = "always", None
        payload = {"alerts": [{"status": "firing", "fingerprint": "test",
                               "labels": {"alertname": "NotifierTest", "group": "test", "severity": "page"},
                               "annotations": {"summary": "Test page from incidents.notify. Nothing is wrong."}}]}
        asyncio.run(notifier.handle(payload))
        return 1 if notifier.failures else 0
    from aiohttp import web

    try:
        keys = api_keys(config, args.host, notifier.book.registry)
        oidc = Oidc(config["oidc"]) if "oidc" in config else None
        if oidc and not (keys and oidc.roles):
            raise ValueError("oidc needs keys_file, because Alertmanager signs in with a key, and roles")
    except (OSError, ValueError) as error:
        parser.error(str(error))
    web.run_app(create_app(notifier, keys, oidc, config.get("alertmanager_url")), host=args.host, port=args.port, print=None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
