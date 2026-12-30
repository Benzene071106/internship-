"""The marks of the soak with a fake model. The soak itself takes 5 hours and runs on GitHub Actions."""
import pytest

from stress.incident_soak import END, GROWTH_MIB, STACKS, growth, judge, tickets


def test_the_plan_is_the_one_that_was_written_down():
    tiers = [event.tier for events in STACKS for event in events * 3 + (END,)]
    assert (tiers.count("page"), tiers.count("ticket"), tiers.count("none")) == (36, 6, 33)
    assert not any("gateway" in event.name for event in STACKS[0])
    hours = max(sum(event.seconds + event.recovery for event in events * 3 + (END,)) for events in STACKS) / 3600
    assert hours < 5.2


def test_memory_is_compared_between_the_same_events():
    events = [{"start": 100.0 * n} for n in range(7)]  # Three times through two events, and the end.
    rows = [{"t": t, "pid": 1, "rss_mib": 50 + 30 * (t < 200) + 10 * ((t // 100) % 2) + t / 3600 * 5} for t in range(0, 650, 10)]
    assert growth(rows, events, 3) == pytest.approx(5)
    assert growth(rows + [{"t": 640, "pid": 2, "rss_mib": 1}], events, 3) is None and growth(rows, events, 2) is None


def test_every_incident_needs_one_ticket_that_ends_with_it():
    def row(name, status):
        return {"incident": {"id": name, "status": status, "severity": "page"}}

    def issue(name, status):
        return {"labels": ["ops-incident", f"ops-{name}"], "status": status}
    rows = [row("a", "open"), row("a", "resolved"), row("b", "open")]
    good = {"OPS-1": issue("a", "Done"), "OPS-2": issue("b", "To Do")}
    assert list(tickets(rows, good)[1].values()) == [1, 0, 0]
    assert list(tickets(rows, {"OPS-1": issue("a", "To Do")})[1].values()) == [1, 1, 1]
    assert list(tickets(rows, {**good, "OPS-3": issue("a", "Done"), "OPS-4": issue("c", "Done")})[1].values()) == [1, 2, 0]


def test_one_miss_one_false_page_or_no_memory_reading_fails():
    good = {"faults": 36, "detected": 36, "false_pages": 0, "pages_per_incident": 1.0}
    events = [{"tier": "ticket", "detected": True}]
    assert all(row["passed"] for row in judge(good, events, {"x": 0}, {"notifier": GROWTH_MIB}))
    for args in (({**good, "detected": 35}, events, {}, {}), ({**good, "false_pages": 1}, events, {}, {}), (good, [{"tier": "ticket", "detected": False}], {}, {}),
                 (good, events, {"x": 1}, {}), (good, events, {}, {"notifier": None}), (good, events, {}, {"notifier": GROWTH_MIB + 0.1})):
        assert not all(row["passed"] for row in judge(*args))
