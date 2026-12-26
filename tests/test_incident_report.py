import json

import pytest

from incidents import notify, report
from test_incident_notify import Clock, alert, payload
from test_incident_paging import PLAN, Fixed, at
from incidents.oncall import Schedule

DAY = 86400


def test_the_report_counts_what_really_happened(tmp_path, capsys):
    clock = Clock()
    clock.t = at("2026-12-29T23:30")  # Outside the hours of the plan.
    plan = Schedule({**PLAN, "hours": "08:00-23:00"})
    book = notify.IncidentBook(clock=clock, oncall=Fixed({**PLAN, "hours": "08:00-23:00"}), causes=notify.CAUSES, state=tmp_path / "s.sqlite")

    def fire(name, minutes, severity="page", ack=None):
        book.ingest(payload(alert(name=name, group="-", severity=severity, fp=name)))
        if ack:
            clock.t += ack * 60
            book.ack(next(i.id for i in book.open_incidents() if i.alertname == name), "asha")
        clock.t += minutes * 60
    begin = clock.t
    fire("VLLMStalled", 1, ack=2)
    fire("GatewayTTFTSlow", 5)  # Held back.
    for name in ("GatewayTTFTSlow", "VLLMStalled"):
        book.ingest(payload(alert(name=name, group="-", fp=name, status="resolved")))
    clock.t += 600
    fire("VLLMStalled", 6)  # Back after 10 minutes, and nobody answers.
    book.escalate_due()
    fire("GPUHardwareError", 1)
    fire("RequestQueueBuilding", 1, severity="ticket")
    end = begin + 5 * DAY
    rows = report.read_rows({"state": tmp_path / "s.sqlite"})
    found = report.summary(rows, begin, end, 300, plan)
    assert (found["incidents"], found["pages"], found["held"], found["tickets"], found["open"]) == (5, 3, 1, 1, 3)
    assert found["ack_s"] == {"median": 120, "p90": 120, "count": 1} and found["acked_in_time"] == pytest.approx(1 / 3)
    assert found["escalated"] == 1 and found["again"] == [("VLLMStalled", 1)]
    assert found["people"]["asha"] == {"pages": 3, "worst_week": 3, "worst_night": 3} and found["people"]["ravi"]["pages"] == 1
    first = next(row["id"] for row in rows if row["alertname"] == "VLLMStalled")
    assert found["to_review"] == [first]
    book.review(first, "asha", "https://example/postmortem")
    assert report.summary(report.read_rows({"state": tmp_path / "s.sqlite"}), begin, end, 300, plan)["to_review"] == []
    text = report.markdown(found, report.summary(rows, begin - DAY, begin))
    assert "Too much for asha" in text and first in text and "| Pages that rang | 3 | 0 |" in text


def test_the_command_reads_the_file_and_changes_nothing(tmp_path, capsys):
    notify.IncidentBook(state=tmp_path / "s.sqlite").ingest(payload(alert()))
    before = (tmp_path / "s.sqlite").read_bytes()
    (tmp_path / "n.yaml").write_text(json.dumps({"state": str(tmp_path / "s.sqlite"), "channels": []}), encoding="utf-8")
    report.main(["--config", str(tmp_path / "n.yaml")])
    assert "| Incidents | 1 | 0 |" in capsys.readouterr().out and (tmp_path / "s.sqlite").read_bytes() == before
    report.main(["--config", str(tmp_path / "n.yaml"), "--json"])
    assert json.loads(capsys.readouterr().out)["now"]["tickets"] == 1
    (tmp_path / "n.yaml").write_text("state: missing.sqlite", encoding="utf-8")
    with pytest.raises(SystemExit):
        report.main(["--config", str(tmp_path / "n.yaml")])


def test_only_a_resolved_incident_can_be_reviewed():
    book = notify.IncidentBook()
    (_, incident), = book.ingest(payload(alert()))
    with pytest.raises(ValueError):
        book.review(incident.id, "asha", "x")


def test_the_postmortem_keeps_what_the_machine_knows_apart_from_what_a_person_must_say(tmp_path):
    book = notify.IncidentBook(postmortems=tmp_path)
    (_, incident), = book.ingest(payload(alert(severity="page", summary="slow | very")))
    book.ack(incident.id, "asha")
    book.resolve(incident.id, "asha", "restarted")
    text = (tmp_path / f"{incident.id}.md").read_text(encoding="utf-8")
    assert "## To be written by a person" in text and "restarted" in text and "| Action | Owner | Due |" in text
