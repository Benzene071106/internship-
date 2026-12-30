import json
import os
import re
import shlex
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

import pytest

from incidents import notify
from incidents.notify import IncidentBook

ROOT = Path(__file__).resolve().parents[1]


def alert(fingerprint="a", status="firing", name="Example", severity="ticket"):
    return {"alerts": [{"status": status, "fingerprint": fingerprint,
                        "labels": {"alertname": name, "group": "alpha", "severity": severity},
                        "annotations": {"summary": "s", "runbook_url": "https://example/r"}}]}


def failures(book):
    return book.registry.get_sample_value("incident_store_failures_total")


def test_restart_keeps_the_incident_and_its_history(tmp_path):
    now = [100.0]

    def start():
        return IncidentBook(clock=lambda: now[0], escalate_after_s=50, postmortems=tmp_path / "pm", state=tmp_path / "s.sqlite")
    book = start()
    (_, first), = book.ingest(alert())
    book.ingest(alert("b"))
    now[0] = 110
    book.ack(first.id, "asha")
    book.assign(first.id, "ravi")

    book = start()
    again, = book.open_incidents()
    assert again == first and book.lookup(first.id) is again
    assert (again.assignee, again.acked_at, again.runbook_url) == ("ravi", 110, "https://example/r")
    assert book.ingest(alert()) == []  # The repeated webhook belongs to the same incident.
    assert book.ingest(alert(status="resolved")) == []  # Alert b is still firing.
    now[0] = 200
    assert book.escalate_due() == []  # Acknowledged before the restart.
    book.resolve(first.id, "ravi", "restarted vLLM")

    book = start()
    assert book.open_incidents() == []
    assert [entry["event"] for entry in book.lookup(first.id).timeline] == ["opened", "acked", "assigned", "resolved"]
    assert book.ingest(alert("b")) == []  # Resolved by a person while still firing.
    (event, second), = book.ingest(alert("c"))
    assert event == "opened" and second.id != first.id
    book = start()
    assert [incident.id for incident in book.open_incidents()] == [second.id]
    assert book.by_id[first.id].status == "resolved"  # Its postmortem is still to be written.
    with sqlite3.connect(tmp_path / "s.sqlite") as database:
        assert database.execute("SELECT status FROM incidents ORDER BY opened_at").fetchall() == [("resolved",), ("open",)]


def test_deadline_that_passed_during_the_outage_escalates(tmp_path):
    now = [100.0]
    settings = dict(clock=lambda: now[0], escalate_after_s=50, state=tmp_path / "s.sqlite")
    IncidentBook(**settings).ingest(alert(severity="page"))
    now[0] = 1000
    assert [event for event, _ in IncidentBook(**settings).escalate_due()] == ["escalated"]
    assert IncidentBook(**settings).escalate_due() == []


def test_disk_failure_never_stops_alerts_and_is_repaired(tmp_path, capsys):
    blocker = tmp_path / "folder"
    blocker.write_text("a file where the folder should be", encoding="utf-8")
    book = IncidentBook(state=blocker / "s.sqlite")
    (event, first), = book.ingest(alert())
    assert event == "opened" and failures(book) == 1
    assert "incident store write failed" in capsys.readouterr().err
    blocker.unlink()
    book.ingest(alert(name="Other"))
    assert failures(book) == 1
    assert {incident.alertname for incident in IncidentBook(state=blocker / "s.sqlite").open_incidents()} == {"Example", "Other"}
    assert first.id in IncidentBook(state=blocker / "s.sqlite").by_id


@pytest.mark.parametrize("damage", ["not a database", "bad row", "old row"])
def test_unreadable_state_starts_empty_and_keeps_the_evidence(tmp_path, damage, monkeypatch):
    path = tmp_path / "s.sqlite"
    if damage == "not a database":
        path.write_bytes(b"garbage" * 200)
    else:
        IncidentBook(state=path).ingest(alert())
        with sqlite3.connect(path) as database:
            database.execute("UPDATE incidents SET data = ?", ("{" if damage == "bad row" else '{"id": "x"}',))
        database.close()
    closed = []

    class Connection(sqlite3.Connection):
        def close(self):
            closed.append(True)
            super().close()
    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *args, **options: connect(*args, factory=Connection, **options))
    book = IncidentBook(state=path)
    assert closed == [True]  # Windows cannot rename a file that is still open.
    assert book.open_incidents() == [] and failures(book) == 1
    assert len(list(tmp_path.glob("s.sqlite.unreadable-*"))) == (0 if damage == "old row" else 1)
    book.ingest(alert())
    assert len(IncidentBook(state=path).open_incidents()) == 1


def test_configuration(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    channels = [{"type": "file", "path": str(tmp_path / "log")}]
    assert notify.make_notifier({"channels": channels}).book.store.path == Path("out/incidents.sqlite")
    assert notify.make_notifier({"channels": channels, "state": None}).book.store is None
    (tmp_path / "c.yaml").write_text(json.dumps({"channels": channels, "state": "test.sqlite"}), encoding="utf-8")
    assert notify.main(["--config", "c.yaml", "--test"]) == 0
    assert (tmp_path / "log").exists() and not (tmp_path / "test.sqlite").exists()


def test_a_killed_notifier_comes_back_with_its_open_incident(tmp_path):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    config = tmp_path / "notifier.yaml"
    config.write_text(json.dumps({"channels": [{"type": "file", "path": str(tmp_path / "log")}],
                                  "state": str(tmp_path / "s.sqlite"), "postmortems": str(tmp_path / "pm")}), encoding="utf-8")
    base = f"http://127.0.0.1:{port}"

    def call(path, body=None):
        request = Request(base + path, None if body is None else json.dumps(body).encode(), {"Content-Type": "application/json"})
        with urlopen(request, timeout=5) as reply:
            return json.load(reply)

    def start():
        process = subprocess.Popen([sys.executable, "-m", "incidents.notify", "--config", str(config), "--port", str(port)], cwd=ROOT)
        for _ in range(200):
            try:
                call("/incidents")
                return process
            except (URLError, ConnectionError):
                time.sleep(0.05)
        process.kill()
        pytest.fail("notifier did not start")
    process = start()
    try:
        call("/alerts", alert())
        for _ in range(100):
            opened = call("/incidents")["open"]
            if opened:
                break
            time.sleep(0.05)
        call(f"/incidents/{opened[0]['id']}/ack", {"who": "asha"})
        os.kill(process.pid, getattr(signal, "SIGKILL", signal.SIGTERM))
        process.wait()
        process = start()
        after, = call("/incidents")["open"]
        assert after["id"] == opened[0]["id"] and after["acked_at"]
        assert [entry["event"] for entry in after["timeline"]] == ["opened", "acked"]
    finally:
        process.kill()
        process.wait()


def test_documented_backup_command_restores_a_live_store(tmp_path):
    line, = re.findall(r"^python -c .*sqlite3.*$", (ROOT / "docs/data.md").read_text(encoding="utf-8"), re.M)
    book = IncidentBook(state=tmp_path / "live.sqlite")
    (_, first), = book.ingest(alert())
    command = shlex.split(line.replace("out/incidents.sqlite", "live.sqlite").replace("incidents-backup.sqlite", "backup.sqlite"))
    subprocess.run([sys.executable, *command[1:]], cwd=tmp_path, check=True)
    book.ingest(alert("z", name="Later"))
    restored = IncidentBook(state=tmp_path / "backup.sqlite")
    assert [incident.id for incident in restored.open_incidents()] == [first.id]
    assert [event for event, _ in restored.ingest(alert("z", name="Later"))] == ["opened"]
