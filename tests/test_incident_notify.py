import asyncio
import json

import aiohttp
from aiohttp import web
import pytest

from incidents import notify


def payload(*alerts):
    return {"alerts": list(alerts)}


def alert(status="firing", name="SLOBurnFast", group="ChatGPT-API log", severity="ticket", fp="a1", summary=""):
    return {"status": status, "fingerprint": fp,
            "labels": {"alertname": name, "group": group, "severity": severity},
            "annotations": {"summary": summary} if summary else {}}


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


def test_open_dedupe_escalate_remind_resolve():
    clock = Clock()
    book = notify.IncidentBook(reminder_s=600, clock=clock)
    assert [e for e, _ in book.ingest(payload(alert()))] == ["opened"]
    clock.t += 60
    assert book.ingest(payload(alert())) == []                      # same alert again: no message
    assert [e for e, _ in book.ingest(payload(alert(severity="page")))] == ["escalated"]
    clock.t += 601
    assert [e for e, _ in book.ingest(payload(alert(severity="page")))] == ["still open"]
    events = book.ingest(payload(alert(status="resolved")))
    assert [e for e, _ in events] == ["resolved"]
    assert events[0][1].resolved_at == clock.t
    assert [e for e, _ in book.ingest(payload(alert()))] == ["opened"]  # a new incident after resolve


def test_incident_resolves_only_when_all_its_alerts_resolve():
    book = notify.IncidentBook(clock=Clock())
    book.ingest(payload(alert(fp="a1"), alert(fp="a2")))
    assert book.ingest(payload(alert(status="resolved", fp="a1"))) == []
    assert [e for e, _ in book.ingest(payload(alert(status="resolved", fp="a2")))] == ["resolved"]


def test_groups_are_separate_incidents_without_joining_and_watchdog_is_ignored():
    book = notify.IncidentBook(clock=Clock(), join_s=0)
    events = book.ingest(payload(alert(group="A"), alert(group="B", fp="b"), alert(name="Watchdog", fp="w")))
    assert sorted(i.group for _, i in events) == ["A", "B"]


def test_groups_hit_by_the_same_fault_share_one_incident_and_later_ones_do_not(tmp_path):
    clock = Clock()

    def start():
        return notify.IncidentBook(clock=clock, join_s=600, state=tmp_path / "state.sqlite")
    book = start()
    (event, first), = book.ingest(payload(alert(group="A"), alert(group="B", fp="b"), alert(name="Other", group="B", fp="o")))[:1]
    assert event == "opened" and first.groups == ["A", "B"] and len(book.open_incidents()) == 2
    subject, text = notify.render("opened", first)
    assert subject == "[INCIDENT OPEN] SLOBurnFast - A and 1 more" and "Groups: A, B" in text
    clock.t += 300
    assert book.ingest(payload(alert(group="C", fp="c"))) == [] and first.groups == ["A", "B", "C"]
    assert [entry["event"] for entry in first.timeline] == ["opened", "also affects B", "also affects C"]
    book = start()  # The merged incident survives a restart as one.
    assert len(book.open_incidents()) == 2 and book.lookup(first.id).groups == ["A", "B", "C"]
    clock.t += 301
    (event, second), = book.ingest(payload(alert(group="D", fp="d")))
    assert event == "opened" and second.groups == ["D"]  # A fault that starts later must page.
    assert book.ingest(payload(alert(group="A", status="resolved"), alert(group="B", fp="b", status="resolved"))) == []
    (event, closed), = book.ingest(payload(alert(group="C", fp="c", status="resolved")))
    assert event == "resolved" and closed.id == first.id
    assert [incident.groups for incident in book.open_incidents() if incident.alertname == "SLOBurnFast"] == [["D"]]
    assert book.ingest(payload(alert(group="B", fp="b2"))) == [] and second.groups == ["D", "B"]  # Joins the newer one.


def test_a_joining_group_with_a_higher_severity_notifies():
    book = notify.IncidentBook(clock=Clock())
    book.ingest(payload(alert(group="A")))
    (event, incident), = book.ingest(payload(alert(group="B", fp="b", severity="page")))
    assert event == "escalated" and incident.severity == "page" and incident.groups == ["A", "B"]


def change(status="firing", fp="c", summary="gateway on g was restarted"):
    raised = alert(name="ServingProcessRestarted", fp=fp, status=status, summary=summary)
    raised["labels"].update(kind="change", severity="info")
    return raised


def test_a_change_is_a_line_in_the_timeline_and_not_an_incident():
    clock = Clock()
    book = notify.IncidentBook(clock=clock)
    assert book.ingest(payload(change())) == [] and not book.incidents
    clock.t += 120
    assert book.ingest(payload(change())) == []  # A repeat is not a second change.
    (_, incident), = book.ingest(payload(alert()))
    assert [(entry["event"], entry["ts"]) for entry in incident.timeline] == [
        ("change: gateway on g was restarted", clock.t - 120), ("opened", clock.t)]
    assert "Shortly before:\n- " in notify.render("opened", incident)[1]
    book.ingest(payload(change("resolved"), change(fp="d", summary="deploy")))  # While the incident is open.
    assert [entry["event"] for entry in incident.timeline][2:] == ["change: deploy"]
    clock.t += notify.CHANGE_WINDOW_S + 1
    (_, later), = book.ingest(payload(alert(name="Other", fp="o")))
    assert [entry["event"] for entry in later.timeline] == ["opened"]
    book.ingest(payload(change()))  # The same process restarts again after its first alert had resolved.
    assert later.timeline[-1]["event"] == "change: gateway on g was restarted"


def test_changes_reach_the_store(tmp_path):
    book = notify.IncidentBook(clock=Clock(), state=tmp_path / "state.sqlite")
    book.ingest(payload(alert()))
    book.ingest(payload(change()))
    (incident,) = notify.IncidentBook(clock=Clock(), state=tmp_path / "state.sqlite").open_incidents()
    assert incident.timeline[-1]["event"] == "change: gateway on g was restarted"


def test_render_contains_the_facts():
    clock = Clock()
    book = notify.IncidentBook(clock=clock)
    _, incident = book.ingest(payload(alert(summary="TTFT burn 14x")))[0]
    clock.t += 300
    _, incident = book.ingest(payload(alert(status="resolved")))[0]
    subject, text = notify.render("resolved", incident, "http://127.0.0.1:3000")
    assert subject == "[RESOLVED] SLOBurnFast - ChatGPT-API log"
    assert "after 5.0 min" in text and "TTFT burn 14x" in text and "Dashboard: http://127.0.0.1:3000" in text


class Recorder:
    def __init__(self, fail_times=0):
        self.sent, self.fail_times = [], fail_times

    async def send(self, subject, text, incident):
        if self.fail_times:
            self.fail_times -= 1
            raise RuntimeError("boom")
        self.sent.append((subject, text))


def test_retries_then_succeeds_and_failure_never_raises():
    ok, bad = Recorder(fail_times=1), Recorder(fail_times=99)
    notifier = notify.Notifier([ok, bad], notify.IncidentBook(clock=Clock()), retries=2, backoff_s=0)
    asyncio.run(notifier.handle(payload(alert())))
    assert len(ok.sent) == 1 and bad.sent == [] and notifier.failures == 1


def test_rate_limit_counts_suppressed_and_mentions_them():
    clock, rec = Clock(), Recorder()
    notifier = notify.Notifier([rec], notify.IncidentBook(clock=clock, join_s=0), max_per_minute=2, clock=clock)
    asyncio.run(notifier.handle(payload(*[alert(group=f"g{i}", fp=f"f{i}") for i in range(5)])))
    assert len(rec.sent) == 2 and notifier.suppressed == 3
    clock.t += 61
    asyncio.run(notifier.handle(payload(alert(group="late", fp="z"))))
    assert "3 more notifications were rate-limited" in rec.sent[-1][1]


def test_a_flood_of_tickets_cannot_hold_back_a_page():
    clock, rec = Clock(), Recorder()
    notifier = notify.Notifier([rec], notify.IncidentBook(clock=clock, join_s=0), max_per_minute=2, clock=clock)
    tickets = [alert(group=f"g{i}", fp=f"f{i}") for i in range(5)]
    asyncio.run(notifier.handle(payload(*tickets, alert(name="GatewayDown", fp="p", severity="page"))))
    assert [subject.split("] ")[1].split(" -")[0] for subject, *_ in rec.sent] == ["SLOBurnFast", "SLOBurnFast", "GatewayDown"]


def test_each_channel_hears_only_what_it_asked_for(tmp_path):
    clock = Clock()
    config = {"channels": [{"type": "file", "path": tmp_path / name, "when": name} for name in notify.WHEN]}
    book = notify.IncidentBook(clock=clock, escalate_after_s=300)
    notifier = notify.Notifier(notify.build_channels(config), book, clock=clock)

    def heard():
        return [(tmp_path / name).read_text(encoding="utf-8").count("\n") if (tmp_path / name).exists() else 0 for name in notify.WHEN]
    asyncio.run(notifier.handle(payload(alert())))
    assert heard() == [1, 0, 0]
    asyncio.run(notifier.handle(payload(alert(name="GatewayDown", fp="p", severity="page"))))
    assert heard() == [2, 1, 0]
    (ticket, page) = book.open_incidents()
    book.ack(ticket.id, "asha")
    clock.t += 301
    asyncio.run(notifier.deliver(book.escalate_due()))
    assert heard() == [3, 2, 1]
    asyncio.run(notifier.handle(payload(alert(name="GatewayDown", fp="p", severity="page", status="resolved"))))
    assert heard() == [4, 3, 2]  # The second person also hears that it is over.
    with pytest.raises(ValueError, match="always, page, unacknowledged"):
        notify.build_channels({"channels": [{"type": "file", "path": "x", "when": "never"}]})


def test_email_channel_builds_message_and_logs_in_from_env(monkeypatch):
    calls = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            calls["server"] = (host, port, timeout)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def starttls(self):
            calls["tls"] = True

        def login(self, user, password):
            calls["login"] = (user, password)

        def send_message(self, message):
            calls["message"] = message

    monkeypatch.setenv("T_SMTP_USER", "bot@example.com")
    monkeypatch.setenv("T_SMTP_PASS", "secret")
    channel = notify.EmailChannel("smtp.example.com", 587, "bot@example.com", ["oncall@example.com"],
                                  "T_SMTP_USER", "T_SMTP_PASS", smtp_factory=FakeSMTP)
    incident = notify.IncidentBook(clock=Clock()).ingest(payload(alert()))[0][1]
    asyncio.run(channel.send("[INCIDENT OPEN] x", "body", incident))
    assert calls["server"] == ("smtp.example.com", 587, 10.0) and calls["tls"]
    assert calls["login"] == ("bot@example.com", "secret")
    assert calls["message"]["To"] == "oncall@example.com" and calls["message"].get_content().strip() == "body"


def test_webhook_styles(monkeypatch):
    incident = notify.IncidentBook(clock=Clock()).ingest(payload(alert()))[0][1]
    assert notify.WebhookChannel("X", "slack").body("s", "t", incident) == {"text": "t"}
    assert notify.WebhookChannel("X", "discord").body("s", "t", incident) == {"content": "t"}
    monkeypatch.setenv("X", "https://ntfy.example/ops-abc123")
    incident.severity, incident.runbook_url = "page", "https://runbook"
    assert notify.WebhookChannel("X", "ntfy").body("s", "t", incident) == {
        "topic": "ops-abc123", "title": "s", "message": "t", "priority": 5, "click": "https://runbook"}
    incident.severity = "ticket"
    assert notify.WebhookChannel("X", "ntfy").body("s", "t", incident)["priority"] == 3
    assert notify.WebhookChannel("X", "generic").body("s", "t", incident)["incident"]["group"] == "ChatGPT-API log"


def test_config_refuses_inline_secrets(tmp_path):
    path = tmp_path / "n.yaml"
    path.write_text("channels:\n  - type: webhook\n    url: https://hooks.example/abc\n")
    with pytest.raises(ValueError, match="environment variables"):
        notify.load_config(path)


def test_example_config_loads_and_builds():
    config = notify.load_config("configs/notify.example.yaml")
    assert [type(c).__name__ for c in notify.build_channels(config)] == ["FileChannel"]


def test_end_to_end_alertmanager_webhook_to_slack_style_receiver(tmp_path, monkeypatch):
    received = []

    async def hook(request):
        received.append(await request.json())
        return web.json_response({"ok": True})

    async def run():
        sink = web.Application()
        sink.router.add_post("/hook", hook)
        sink_runner = web.AppRunner(sink)
        await sink_runner.setup()
        site = web.TCPSite(sink_runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        monkeypatch.setenv("T_HOOK", f"http://127.0.0.1:{port}/hook")
        notifier = notify.Notifier([notify.WebhookChannel("T_HOOK"), notify.FileChannel(tmp_path / "n.jsonl")],
                                   notify.IncidentBook())
        runner = web.AppRunner(notify.create_app(notifier))
        await runner.setup()
        app_site = web.TCPSite(runner, "127.0.0.1", 0)
        await app_site.start()
        app_port = app_site._server.sockets[0].getsockname()[1]
        async with aiohttp.ClientSession() as session:
            async with session.post(f"http://127.0.0.1:{app_port}/alerts", json=payload(alert(severity="page"))) as r:
                assert r.status == 200
            for _ in range(50):
                if received:
                    break
                await asyncio.sleep(0.05)
            async with session.get(f"http://127.0.0.1:{app_port}/incidents") as r:
                state = await r.json()
            async with session.post(f"http://127.0.0.1:{app_port}/alerts", data=b"not json") as r:
                bad = r.status
        await runner.cleanup()
        await sink_runner.cleanup()
        return state, bad

    state, bad = asyncio.run(run())
    assert received and received[0]["text"].startswith("[INCIDENT OPEN] SLOBurnFast (page)")
    assert state["open"][0]["group"] == "ChatGPT-API log" and bad == 400
    line = json.loads((tmp_path / "n.jsonl").read_text().splitlines()[0])
    assert line["incident"]["severity"] == "page"


def test_malformed_alert_does_not_drop_the_rest_of_the_batch():
    book = notify.IncidentBook(clock=lambda: 100.0)
    events = book.ingest({"alerts": [
        1, "x", None,
        {"status": "firing", "labels": {"alertname": "A", "group": "g"}, "annotations": "not a mapping"},
        {"status": "firing", "labels": {"alertname": "B", "group": "g"},
         "annotations": {"summary": "kept", "runbook_url": "http://r"}},
    ]})
    names = {incident.alertname: incident for _, incident in events}
    assert set(names) == {"A", "B"}
    assert names["B"].summary == "kept" and names["B"].runbook_url == "http://r"
    assert book.ingest([1, 2]) == [] and book.ingest({"alerts": "x"}) == []


def test_alerts_endpoint_rejects_non_object_payloads(tmp_path):
    async def exercise():
        notifier = notify.Notifier([notify.FileChannel(tmp_path / "n.jsonl")],
                                   notify.IncidentBook(postmortems=tmp_path / "pm"))
        runner = web.AppRunner(notify.create_app(notifier))
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = runner.addresses[0][1]
        try:
            async with aiohttp.ClientSession() as session:
                for body, status in (([1, 2], 400), ({"alerts": "x"}, 400), ({"alerts": [1, {}]}, 200)):
                    async with session.post(f"http://127.0.0.1:{port}/alerts", json=body) as response:
                        assert response.status == status
                        if status == 200:
                            assert (await response.json())["accepted"] == 1
        finally:
            await runner.cleanup()
    asyncio.run(exercise())


def test_an_unwritable_postmortem_does_not_keep_the_incident_open(tmp_path):
    (tmp_path / "file").write_text("", encoding="utf-8")
    book = notify.IncidentBook(clock=Clock(), postmortems=tmp_path / "file" / "postmortems")
    book.ingest(payload(alert()))
    events = book.ingest(payload(alert(status="resolved"), alert(name="Next", fp="n")))
    assert [event for event, _ in events] == ["resolved", "opened"]  # The rest of the batch is handled too.
    assert book.registry.get_sample_value("incident_postmortem_failures_total") == 1


def test_ntfy_gets_json_at_the_root_of_its_server(monkeypatch):
    received = []

    async def run():
        async def hook(request):
            received.append((request.path, await request.json()))
            return web.Response()
        app = web.Application()
        app.router.add_post("/", hook)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        monkeypatch.setenv("T_NTFY", f"http://127.0.0.1:{runner.addresses[0][1]}/ops-abc123")
        incident = notify.IncidentBook(clock=Clock()).ingest(payload(alert(severity="page")))[0][1]
        await notify.WebhookChannel("T_NTFY", "ntfy").send("subject", "text", incident)
        await runner.cleanup()
    asyncio.run(run())
    ((path, body),) = received
    assert path == "/" and body["topic"] == "ops-abc123" and body["priority"] == 5
