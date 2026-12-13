"""Turn Alertmanager webhooks into incident messages.

Alertmanager (monitoring/alertmanager.yml) posts alert groups to
http://127.0.0.1:8010/alerts. This service groups alerts into incidents, keyed
by (alertname, user group), and sends a message when an incident opens,
escalates in severity, is still open after the reminder interval, or resolves.

Channels: email (SMTP, standard library), webhook (Slack, Discord, Microsoft
Teams or a plain JSON receiver) and a JSONL file. Secrets come from environment
variables named in the config, never from the config file itself.

The receiver answers Alertmanager at once; sending happens in the background
with a timeout and bounded retries, so a slow or failing channel never blocks
or crashes alert intake. Runs out of band: it never touches the request path.
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.message import EmailMessage
import json
import os
from pathlib import Path
import smtplib
import sys
import time

import yaml

SEVERITY_RANK = {"info": 0, "ticket": 1, "warning": 1, "page": 2, "critical": 3}
IGNORED_ALERTS = {"Watchdog"}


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

    def as_dict(self):
        return {"alertname": self.alertname, "group": self.group, "severity": self.severity,
                "status": self.status, "opened_at": _iso(self.opened_at),
                "resolved_at": _iso(self.resolved_at) if self.resolved_at else None,
                "alerts": len(self.fingerprints), "summary": self.summary}


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class IncidentBook:
    """Pure incident state machine; the clock is injectable for tests."""

    def __init__(self, reminder_s=3600.0, clock=time.time):
        self.reminder_s = reminder_s
        self.clock = clock
        self.incidents: dict[tuple, Incident] = {}

    def ingest(self, payload):
        """Apply one Alertmanager webhook payload; return (event, incident) pairs to notify."""
        now = self.clock()
        events = []
        for alert in payload.get("alerts") or []:
            labels = alert.get("labels") or {}
            name = labels.get("alertname", "unknown")
            if name in IGNORED_ALERTS:
                continue
            key = (name, labels.get("group", "-"))
            fingerprint = alert.get("fingerprint") or json.dumps(labels, sort_keys=True)
            severity = labels.get("severity", "warning")
            summary = (alert.get("annotations") or {}).get("summary", "")
            incident = self.incidents.get(key)
            if alert.get("status") == "resolved":
                if incident and incident.status == "open":
                    incident.fingerprints.discard(fingerprint)
                    incident.last_seen = now
                    if not incident.fingerprints:
                        incident.status, incident.resolved_at = "resolved", now
                        events.append(("resolved", incident))
                continue
            if incident is None or incident.status == "resolved":
                incident = Incident(key, name, key[1], severity, now, now, summary, {fingerprint})
                self.incidents[key] = incident
                events.append(("opened", incident))
                continue
            incident.fingerprints.add(fingerprint)
            incident.last_seen = now
            incident.summary = summary or incident.summary
            if _rank(severity) > _rank(incident.severity):
                incident.severity = severity
                events.append(("escalated", incident))
            elif now - incident.last_notified >= self.reminder_s:
                events.append(("still open", incident))
        for _, incident in events:
            incident.last_notified = now
        return events

    def open_incidents(self):
        return [i for i in self.incidents.values() if i.status == "open"]


def render(event, incident, dashboard_url=""):
    tag = {"opened": "INCIDENT OPEN", "escalated": "INCIDENT ESCALATED",
           "still open": "INCIDENT STILL OPEN", "resolved": "RESOLVED"}[event]
    lines = [f"[{tag}] {incident.alertname} ({incident.severity})",
             f"Group: {incident.group}",
             f"Since: {_iso(incident.opened_at)}"]
    if incident.resolved_at:
        minutes = (incident.resolved_at - incident.opened_at) / 60
        lines.append(f"Resolved: {_iso(incident.resolved_at)} after {minutes:.1f} min")
    if incident.summary:
        lines.append(f"Summary: {incident.summary}")
    if dashboard_url:
        lines.append(f"Dashboard: {dashboard_url}")
    return f"[{tag}] {incident.alertname} - {incident.group}", "\n".join(lines)


class FileChannel:
    def __init__(self, path):
        self.path = Path(path)

    async def send(self, subject, text, incident):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"subject": subject, "text": text, "incident": incident.as_dict()}) + "\n")


class WebhookChannel:
    """Slack/Teams take {"text"}, Discord takes {"content"}, generic gets the incident too."""

    def __init__(self, url_env, style="slack", timeout_s=5.0):
        self.url_env, self.style, self.timeout_s = url_env, style, timeout_s

    def body(self, subject, text, incident):
        if self.style == "discord":
            return {"content": text[:1900]}
        if self.style == "generic":
            return {"subject": subject, "text": text, "incident": incident.as_dict()}
        return {"text": text}

    async def send(self, subject, text, incident):
        import aiohttp

        url = os.environ.get(self.url_env, "")
        if not url:
            raise RuntimeError(f"webhook URL env var {self.url_env} is not set")
        timeout = aiohttp.ClientTimeout(total=self.timeout_s)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(url, json=self.body(subject, text, incident)) as response:
                if response.status >= 300:
                    raise RuntimeError(f"webhook returned HTTP {response.status}")


class EmailChannel:
    def __init__(self, host, port, sender, recipients, user_env="", password_env="",
                 starttls=True, timeout_s=10.0, smtp_factory=smtplib.SMTP):
        self.host, self.port, self.sender = host, int(port), sender
        self.recipients = list(recipients)
        self.user_env, self.password_env = user_env, password_env
        self.starttls, self.timeout_s, self.smtp_factory = starttls, timeout_s, smtp_factory

    def _send_blocking(self, subject, text):
        message = EmailMessage()
        message["Subject"], message["From"], message["To"] = subject, self.sender, ", ".join(self.recipients)
        message.set_content(text)
        with self.smtp_factory(self.host, self.port, timeout=self.timeout_s) as smtp:
            if self.starttls:
                smtp.starttls()
            user = os.environ.get(self.user_env, "") if self.user_env else ""
            if user:
                smtp.login(user, os.environ.get(self.password_env, ""))
            smtp.send_message(message)

    async def send(self, subject, text, incident):
        await asyncio.to_thread(self._send_blocking, subject, text)


def build_channels(config):
    channels = []
    for item in config.get("channels") or []:
        kind = item.get("type")
        if kind == "file":
            channels.append(FileChannel(item["path"]))
        elif kind == "webhook":
            channels.append(WebhookChannel(item["url_env"], item.get("style", "slack")))
        elif kind == "email":
            channels.append(EmailChannel(item["host"], item.get("port", 587), item["from"], item["to"],
                                         item.get("user_env", ""), item.get("password_env", ""),
                                         item.get("starttls", True)))
        else:
            raise ValueError(f"unknown channel type: {kind!r}")
    if not channels:
        raise ValueError("config has no channels")
    return channels


class Notifier:
    def __init__(self, channels, book=None, dashboard_url="", max_per_minute=10,
                 retries=3, backoff_s=1.0, clock=time.time, log=sys.stderr):
        self.channels, self.book = channels, book or IncidentBook()
        self.dashboard_url, self.max_per_minute = dashboard_url, max_per_minute
        self.retries, self.backoff_s, self.clock, self.log = retries, backoff_s, clock, log
        self.sent_times: list[float] = []
        self.suppressed = 0
        self.failures = 0

    async def _deliver(self, channel, subject, text, incident):
        for attempt in range(1, self.retries + 1):
            try:
                await channel.send(subject, text, incident)
                return True
            except Exception as exc:  # a channel must never break intake
                print(f"notify: {type(channel).__name__} attempt {attempt} failed: {exc}", file=self.log, flush=True)
                if attempt < self.retries:
                    await asyncio.sleep(self.backoff_s * attempt)
        self.failures += 1
        return False

    def _allow(self):
        now = self.clock()
        self.sent_times = [t for t in self.sent_times if now - t < 60]
        if len(self.sent_times) >= self.max_per_minute:
            return False
        self.sent_times.append(now)
        return True

    async def handle(self, payload):
        events = self.book.ingest(payload)
        for event, incident in events:
            if not self._allow():
                self.suppressed += 1
                continue
            subject, text = render(event, incident, self.dashboard_url)
            if self.suppressed:
                text += f"\n({self.suppressed} more notifications were rate-limited; see /incidents)"
                self.suppressed = 0
            await asyncio.gather(*(self._deliver(c, subject, text, incident) for c in self.channels))
        return events


def create_app(notifier):
    from aiohttp import web

    tasks = set()

    async def alerts(request):
        try:
            payload = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            return web.json_response({"error": "invalid JSON"}, status=400)
        task = asyncio.create_task(notifier.handle(payload))
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        return web.json_response({"accepted": len(payload.get("alerts") or [])})

    async def incidents(request):
        return web.json_response({"open": [i.as_dict() for i in notifier.book.open_incidents()],
                                  "failed_deliveries": notifier.failures})

    async def healthz(request):
        return web.Response(text="ok\n")

    app = web.Application(client_max_size=1 << 20)
    app.router.add_post("/alerts", alerts)
    app.router.add_get("/incidents", incidents)
    app.router.add_get("/healthz", healthz)
    return app


def load_config(path):
    config = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    for item in config.get("channels") or []:
        for secret in ("password", "url", "token"):
            if secret in item:
                raise ValueError(f"put secrets in environment variables, not '{secret}' in the config")
    return config


def make_notifier(config):
    return Notifier(build_channels(config), IncidentBook(float(config.get("reminder_minutes", 60)) * 60),
                    config.get("dashboard_url", ""), int(config.get("max_per_minute", 10)))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Send incident messages from Alertmanager webhooks.")
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8010)
    parser.add_argument("--test", action="store_true", help="send one test message to every channel and exit")
    args = parser.parse_args(argv)
    notifier = make_notifier(load_config(args.config))
    if args.test:
        payload = {"alerts": [{"status": "firing", "fingerprint": "test",
                               "labels": {"alertname": "NotifierTest", "group": "test", "severity": "info"},
                               "annotations": {"summary": "Test message from incidents.notify"}}]}
        asyncio.run(notifier.handle(payload))
        return 1 if notifier.failures else 0
    from aiohttp import web

    web.run_app(create_app(notifier), host=args.host, port=args.port, print=None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
