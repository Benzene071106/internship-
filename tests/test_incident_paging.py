"""Who is paged and when, which alerts belong together, and what happens to a message that nobody took."""
import asyncio
from datetime import datetime
import json
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

import pytest
import yaml

from incidents import notify
from incidents.oncall import OnCall, Schedule
from test_incident_notify import Clock, alert, payload

ROOT = Path(__file__).resolve().parents[1]
ZONE = ZoneInfo("Asia/Kolkata")
PLAN = {"timezone": "Asia/Kolkata", "people": ["asha", "ravi", "meera"], "start": "2026-12-28T10:00"}


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=ZONE).timestamp()


def test_turns_change_at_the_handover_and_go_round():
    plan = Schedule(PLAN)
    assert plan.turn(at("2026-12-28T10:00")) == ["asha", "ravi", "meera"]
    assert plan.turn(at("2027-01-04T09:59"))[0] == "asha" and plan.turn(at("2027-01-04T10:00")) == ["ravi", "meera", "asha"]
    assert plan.turn(at("2027-01-18T10:00"))[0] == "asha" and plan.turn(at("2026-12-28T09:59"))[0] == "meera"
    assert plan.handover(at("2027-01-01T00:00")) == datetime(2027, 1, 4, 10)


def test_the_handover_keeps_its_local_time_when_the_clocks_change():
    plan = Schedule({"timezone": "Europe/Berlin", "people": ["a", "b"], "start": "2026-03-23T10:00"})
    before, after = (datetime(2026, 3, 30, 9, 59, tzinfo=plan.zone).timestamp(), datetime(2026, 3, 30, 10, tzinfo=plan.zone).timestamp())
    assert (plan.turn(before)[0], plan.turn(after)[0]) == ("a", "b")


def test_a_swap_covers_both_places_for_its_time_only():
    plan = Schedule({**PLAN, "people": ["asha", "ravi"], "swaps": [
        {"from": "2026-12-30T10:00", "to": "2027-01-02T10:00", "away": "asha", "cover": "ravi"}]})
    assert plan.turn(at("2026-12-30T09:59")) == ["asha", "ravi"] and plan.turn(at("2027-01-02T10:00")) == ["asha", "ravi"]
    assert plan.turn(at("2026-12-31T00:00")) == ["ravi"] and plan.who(1, at("2026-12-31T00:00")) == ["ravi"]


@pytest.mark.parametrize("wrong", [
    {"people": []}, {"people": ["a", "a"]}, {"timezone": "Mars/Base"}, {"start": "2026-12-28T10:00+05:30"}, {"days": 0}, {"days": True},
    {"steps": [{"minutes": 5, "who": "on_call"}]}, {"steps": [{"minutes": 0, "who": "nobody"}]}, {"repeat_minutes": 0},
    {"steps": [{"minutes": 0, "who": "on_call"}, {"minutes": 0, "who": "second"}]}, {"hours": "23:00-08:00"}, {"phone": "1"},
    {"swaps": [{"from": "2027-01-02T10:00", "to": "2026-12-30T10:00", "away": "asha", "cover": "ravi"}]}])
def test_a_wrong_calendar_is_refused(wrong):
    with pytest.raises(ValueError):
        Schedule({**PLAN, **wrong})


def test_the_example_is_valid():
    data = yaml.safe_load((ROOT / "configs/oncall.example.yaml").read_text(encoding="utf-8"))
    assert Schedule(data).turn(at("2026-12-29T00:00")) == ["person-a", "person-b"]


def test_a_changed_file_counts_at_once_and_a_broken_one_does_not(tmp_path, capsys):
    path = tmp_path / "oncall.yaml"
    path.write_text(yaml.safe_dump(PLAN), encoding="utf-8")
    calendar, now = OnCall(path, PLAN["people"]), at("2026-12-29T00:00")
    path.write_text(yaml.safe_dump({**PLAN, "people": ["ravi", "asha"]}), encoding="utf-8")
    assert calendar.current().turn(now)[0] == "ravi"
    path.write_text(yaml.safe_dump({**PLAN, "people": ["somebody", "without", "phone"]}), encoding="utf-8")
    assert calendar.current().turn(now)[0] == "ravi" and calendar.broken and "no channel has person" in capsys.readouterr().err
    with pytest.raises(ValueError, match="no channel has person"):
        OnCall(path, ["asha"])


class Phone:
    def __init__(self, person=None, when="page", label="phone"):
        self.person, self.when, self.label, self.got, self.dead = person, when, label, [], False

    async def send(self, subject, text, incident):
        if self.dead:
            raise OSError("no network")
        self.got.append((subject.split("]")[0].strip("["), incident.alertname))


class Fixed:
    def __init__(self, data):
        self.schedule = Schedule(data)

    def current(self):
        return self.schedule


def team(**options):
    clock = Clock()
    clock.t = at("2026-12-29T00:00")
    phones = {name: Phone(name, label=name) for name in PLAN["people"]}
    chat = Phone(when="always", label="chat")
    book = notify.IncidentBook(clock=clock, oncall=Fixed(PLAN), **options)
    return clock, phones, chat, book, notify.Notifier([*phones.values(), chat], book, clock=clock, retries=1, backoff_s=0)


def run(work):
    return asyncio.run(work)


def test_a_page_goes_to_one_person_and_then_further_until_somebody_answers():
    clock, phones, chat, book, notifier = team()
    (_, incident), = run(notifier.handle(payload(alert(severity="page"))))

    def heard():
        return {name: len(phone.got) for name, phone in phones.items()}
    assert heard() == {"asha": 1, "ravi": 0, "meera": 0}
    for minutes, expected in ((4.9, (1, 0, 0)), (0.2, (2, 1, 0)), (5, (2, 1, 0)), (5, (3, 2, 1)), (14, (3, 2, 1)), (1, (4, 3, 2))):
        clock.t += minutes * 60
        run(notifier.deliver(book.escalate_due()))
        assert tuple(heard().values()) == expected, minutes
    book.ack(incident.id, "ravi")
    clock.t += 3600
    assert book.escalate_due() == []
    run(notifier.handle(payload(alert(severity="page", status="resolved"))))
    assert [phone.got[-1][0] for phone in phones.values()] == ["RESOLVED"] * 3  # Everybody who was woken hears that it is over.
    assert incident.paged == ["asha", "ravi", "meera"] and "asha, ravi, meera" in notify.postmortem(incident)


def test_after_an_outage_there_is_one_message_and_nobody_is_left_out():
    clock, phones, _, book, notifier = team()
    run(notifier.handle(payload(alert(severity="page"))))
    clock.t += 7200
    assert len(book.escalate_due()) == 1 and book.escalate_due() == []
    assert book.open_incidents()[0].paged == ["asha", "ravi", "meera"]


def test_a_ticket_rings_nobody_and_counts_from_when_it_becomes_a_page():
    clock, phones, chat, book, notifier = team()
    run(notifier.handle(payload(alert(severity="ticket"))))
    clock.t += 7200
    assert book.escalate_due() == [] and not phones["asha"].got and len(chat.got) == 1
    run(notifier.handle(payload(alert(severity="page"))))
    assert len(phones["asha"].got) == 1 and book.escalate_due() == []
    clock.t += 301
    assert [event for event, _ in book.escalate_due()] == ["escalated"]


def test_whoever_takes_an_incident_hears_the_rest_of_it():
    _, phones, _, book, notifier = team()
    (_, incident), = run(notifier.handle(payload(alert(severity="page"))))
    book.assign(incident.id, "meera")
    run(notifier.deliver([book.resolve(incident.id, "meera", "done")]))
    assert phones["meera"].got == [("RESOLVED", "SLOBurnFast")] and not phones["ravi"].got


def test_a_calendar_needs_channels_and_channels_with_people_need_a_calendar(tmp_path):
    path = tmp_path / "oncall.yaml"
    path.write_text(yaml.safe_dump(PLAN), encoding="utf-8")
    channels = [{"type": "file", "path": str(tmp_path / f"{name}.jsonl"), "person": name} for name in PLAN["people"]]
    base = {"state": None, "channels": channels}
    assert notify.make_notifier({**base, "oncall": str(path)}).book.oncall.current().people == PLAN["people"]
    with pytest.raises(ValueError, match="calendar"):
        notify.make_notifier(base)
    with pytest.raises(ValueError, match="no channel has person: meera"):
        notify.make_notifier({"state": None, "channels": channels[:1], "oncall": str(path)})


# Alerts that belong together

def linked(**options):
    clock, phones, chat, book, notifier = team(causes=notify.CAUSES, **options)
    return clock, phones["asha"], chat, book, notifier


def page(name, status="firing"):
    return payload(alert(name=name, group="-", severity="page", fp=name, status=status))


def test_a_symptom_of_an_open_page_does_not_ring_again_but_is_written_down():
    clock, phone, chat, book, notifier = linked()
    (_, cause), = run(notifier.handle(page("VLLMStalled")))
    clock.t += 60
    (_, effect), = run(notifier.handle(page("GatewayTTFTSlow")))
    assert [name for _, name in phone.got] == ["VLLMStalled"] and [name for _, name in chat.got] == ["VLLMStalled", "GatewayTTFTSlow"]
    assert effect.cause == cause.id and effect.held and "No page: explained by VLLMStalled" in notify.render("opened", effect)[1]
    book.ack(cause.id, "asha")
    assert effect.acked_at == clock.t  # One answer is enough.
    clock.t += 600
    run(notifier.handle(page("GatewayTTFTSlow", "resolved")))
    run(notifier.handle(page("VLLMStalled", "resolved")))
    clock.t += 600
    assert book.release_due() == [] and phone.got == [("INCIDENT OPEN", "VLLMStalled"), ("RESOLVED", "VLLMStalled")]


def test_a_symptom_that_outlives_its_cause_rings(tmp_path):
    clock, phone, _, book, notifier = linked(state=tmp_path / "s.sqlite")
    run(notifier.handle(page("GatewayDown")))
    clock.t += 30
    run(notifier.handle(page("GatewayServerErrors")))
    book.ack(book.open_incidents()[0].id, "asha")
    run(notifier.handle(page("GatewayDown", "resolved")))
    clock.t += notify.RELEASE_S - 1
    assert book.release_due() == []
    clock.t += 1
    run(notifier.deliver(book.release_due()))
    assert phone.got[-1] == ("INCIDENT OPEN", "GatewayServerErrors") and book.release_due() == [] == book.escalate_due()
    clock.t += 301
    assert [event for event, _ in book.escalate_due()] == ["escalated"]  # The old answer was about the cause.


def test_what_starts_long_after_the_cause_or_belongs_to_a_ticket_rings():
    clock, phone, _, book, notifier = linked()
    run(notifier.handle(page("GPUHardwareError")))
    clock.t += 901
    run(notifier.handle(page("GatewayStalled")))
    assert len(phone.got) == 2
    clock, phone, _, book, notifier = linked()
    run(notifier.handle(payload(alert(name="GatewayDown", group="-", severity="ticket"))))
    run(notifier.handle(page("GatewayStalled")))
    assert [name for _, name in phone.got] == ["GatewayStalled"]


def test_a_cause_that_comes_second_still_rings_and_names_the_first():
    clock, phone, _, book, notifier = linked()
    (_, effect), = run(notifier.handle(page("GatewayTTFTSlow")))
    clock.t += 60
    (_, cause), = run(notifier.handle(page("VLLMStalled")))
    assert len(phone.got) == 2 and effect.cause == cause.id and not effect.held


def test_without_link_causes_every_page_rings():
    clock, phones, _, book, notifier = team()
    run(notifier.handle(page("VLLMStalled")))
    run(notifier.handle(page("GatewayTTFTSlow")))
    assert len(phones["asha"].got) == 2


def test_every_name_in_the_table_is_an_alert_and_no_alert_explains_itself():
    known = (ROOT / "docs/alerts.md").read_text(encoding="utf-8")
    for cause, effects in notify.CAUSES.items():
        assert cause not in effects and all(f"`{name}`" in known for name in {cause, *effects}), cause
        assert not any(cause in notify.CAUSES.get(effect, ()) for effect in effects)  # No circle.


# Messages that nobody took

def test_a_channel_that_was_down_gets_the_last_word_later():
    clock, phones, chat, book, notifier = team()
    chat.dead = True
    (_, incident), = run(notifier.handle(payload(alert(severity="page"))))
    assert incident.unsent == {"chat": "opened"} and len(phones["asha"].got) == 1
    clock.t += 30
    run(notifier.retry())
    chat.dead = False
    clock.t += 30
    run(notifier.retry())
    assert chat.got == []  # Not more than once a minute.
    clock.t += 60
    run(notifier.retry())
    assert chat.got == [("INCIDENT OPEN", "SLOBurnFast")] and incident.unsent == {} and len(phones["asha"].got) == 1
    assert book.registry.get_sample_value("incident_delivery_failures_total", {"channel": "chat"}) == 2


def test_after_a_failure_only_the_newest_message_counts():
    clock, _, chat, book, notifier = team()
    chat.dead = True
    (_, incident), = run(notifier.handle(payload(alert(severity="page"))))
    run(notifier.handle(payload(alert(severity="page", status="resolved"))))
    chat.dead = False
    run(notifier.retry())
    assert chat.got == [("RESOLVED", "SLOBurnFast")]


def test_a_crash_between_storing_and_sending_loses_no_page(tmp_path):
    clock = Clock()
    notify.IncidentBook(clock=clock, state=tmp_path / "s.sqlite").ingest(payload(alert(severity="page")))  # Killed here.
    phone = Phone()

    def start():
        return notify.Notifier([phone], notify.IncidentBook(clock=clock, state=tmp_path / "s.sqlite"), clock=clock)
    run(start().retry())
    assert phone.got == [("INCIDENT OPEN", "SLOBurnFast")]
    run(start().retry())
    assert len(phone.got) == 1


def test_a_slow_channel_does_not_hold_back_the_others():
    clock, phones, chat, book, notifier = team(join_s=0)

    async def exercise():
        gate = asyncio.Event()

        async def slow(*_):
            await gate.wait()
        chat.send = slow
        work = asyncio.create_task(notifier.handle(payload(*(alert(severity="page", name=f"A{n}", fp=str(n)) for n in range(5)))))
        for _ in range(20):
            await asyncio.sleep(0)
        assert len(phones["asha"].got) == 5
        await notifier.retry()  # What is on its way is not sent again.
        gate.set()
        await work
    run(exercise())
    assert len(phones["asha"].got) == 5


def test_slack_text_cannot_call_the_whole_channel(monkeypatch):
    (_, incident), = notify.IncidentBook().ingest(payload(alert(group="<!channel>", summary="a & b")))
    text = notify.WebhookChannel("OPS_X").body(*notify.render("opened", incident), incident)["text"]
    assert "<!channel>" not in text and "&lt;!channel&gt;" in text and "a &amp; b" in text


def test_a_row_from_a_newer_version_is_still_read(tmp_path):
    book = notify.IncidentBook(state=tmp_path / "s.sqlite")
    book.ingest(payload(alert()))
    with sqlite3.connect(tmp_path / "s.sqlite") as database:
        (data,), = database.execute("SELECT data FROM incidents")
        database.execute("UPDATE incidents SET data = ?", (json.dumps({**json.loads(data), "from_the_future": 1}),))
    assert len(notify.IncidentBook(state=tmp_path / "s.sqlite").open_incidents()) == 1
