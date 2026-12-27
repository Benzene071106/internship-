import asyncio
import json

import yaml

from stress.scorecard import EVENT_S, GRACE_S, PLANS, Event, Lane, RECOVERY_S, ROOT, markdown, score


def lane(events, opened, ok=100):
    return {"seed": 1, "events": [{"name": name, "tier": tier, "start": start, "end": start + 300, "seconds": 300}
                                  for name, tier, start in events],
            "opened": [{"at": at, "alert": "A", "group": "g", "severity": severity} for at, severity in opened],
            "warm_up": {"requests": 100, "ok": ok}}


EVENTS = [("quiet", "none", 0), ("fault", "page", 1000), ("second", "page", 2000), ("degraded", "ticket", 3000)]


def test_perfect_run_passes():
    result, events, stray = score([lane(EVENTS, [(1100, "page"), (2400, "page"), (3050, "ticket"), (100, "ticket")])])
    assert (result["recall"], result["precision"], result["pages_per_incident"], result["verdict"], result["valid"]) == (1, 1, 1, "PASS", True)
    assert result["seconds_to_page"] == [100, 400] and stray == []
    assert [row["detected"] for row in events] == [None, True, True, True]


def test_misses_false_pages_and_duplicates_are_counted():
    opened = [(50, "page"), (1100, "page"), (1110, "page"), (1120, "critical"), (2300 + GRACE_S + 1, "page"), (3010, "page")]
    result, events, stray = score([lane(EVENTS, opened)])
    assert (result["detected"], result["faults"], result["true_pages"], result["false_pages"]) == (1, 2, 3, 3)
    assert result["precision"] == 0.5 and result["pages_per_incident"] == 3 and result["verdict"] == "FAIL"
    assert len(stray) == 1 and events[3]["detected"] is False
    text = markdown(result, events, stray)
    assert "**FALSE PAGE**" in text and "**MISSED**" in text and "Recall (faults that paged) | 1/2" in text


def test_silence_and_an_unhealthy_start():
    result, events, stray = score([lane(EVENTS, [], ok=98)])
    assert result["recall"] == 0 and result["precision"] is None and result["verdict"] == "FAIL" and not result["valid"]
    assert "INVALID" in markdown(result, events, stray)


def test_plan_matches_the_document():
    for plan, expected in (("original", [7, 1, 8]), ("new", [7, 2, 7])):
        events = [event for events in PLANS[plan] for event in events]
        assert [sum(event.tier == tier for event in events) for tier in ("page", "ticket", "none")] == expected
        assert len({event.name for event in events}) == len(events)
    assert GRACE_S < RECOVERY_S and EVENT_S == 300
    rules = yaml.safe_load((ROOT / "monitoring/rules/availability.yml").read_text(encoding="utf-8"))
    assert {rule["labels"]["severity"] for group in rules["groups"] for rule in group["rules"]
            if rule["labels"].get("kind") != "change"} <= {"page", "ticket"}


def test_reminders_are_not_new_pages_but_a_ticket_that_becomes_one_is(tmp_path):
    def message(event, name, severity):
        return json.dumps({"subject": f"[INCIDENT {event}] {name}", "notified_at": 50,
                           "incident": {"id": name, "alertname": name, "group": "-", "severity": severity}})
    lane = Lane(tmp_path, 1)
    lane.outcomes, lane.notifications = [], tmp_path / "notifications.jsonl"
    lane.notifications.write_text("\n".join((
        message("OPEN", "Down", "page"), message("ESCALATED", "Down", "page"), message("OPEN", "Slow", "ticket"),
        message("ESCALATED", "Slow", "page"), message("ESCALATED", "Slow", "page"), message("ESCALATED", "Full", "ticket"))), encoding="utf-8")

    async def nothing(*_):
        pass
    lane.start, lane.traffic, lane.inject = nothing, nothing, nothing
    opened = asyncio.run(lane.run([Event("quiet", "none")], None, None, 0))["opened"]
    assert [(row["alert"], row["severity"]) for row in opened] == [("Down", "page"), ("Slow", "ticket"), ("Slow", "page")]
