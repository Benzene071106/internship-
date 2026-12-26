"""Remedies: nothing changes without another person's yes, and nothing runs twice."""
import asyncio
from pathlib import Path
import sys

import aiohttp
import pytest
import yaml

from incidents import runner as running
from incidents.auth import Keys
from incidents.notify import IncidentBook, Notifier, create_app, make_notifier
from incidents.remedies import MAX_OUTPUT, read_catalog
from incidents.runner import Runner, carry_out, command
from test_gateway import serve
from test_incident_auth import line
from test_incident_notify import Clock, Recorder, alert, payload

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable


def say(text, status=0):
    return [PY, "-c", f"import sys; print({text!r}); sys.exit({status})"]


def write(path, text="x"):
    return [PY, "-c", "import sys; open(sys.argv[1], 'a').write(sys.argv[2] + chr(10))", str(path), text]


@pytest.fixture
def catalog(tmp_path):
    log = tmp_path / "done"
    data = {"look": {"what": "look", "changes": False, "alerts": ["Stalled"], "run": [say("all is well")]},
            "restart": {"what": "restart it", "changes": True, "alerts": ["Stalled"], "run": [write(log, "restart by {approver}")]},
            "limit": {"what": "limit a team", "changes": True, "params": {"change": "[0-9]+"}, "run": [write(log, "limit {change}")],
                      "check": say("still bad", 1), "check_seconds": 1, "undo": [write(log, "undo {change}")]},
            "two": {"what": "a big step", "changes": True, "approvals": 2, "run": [say("ok")]}}
    path = tmp_path / "remedies.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def stalled(**options):
    return payload(alert(name="Stalled", severity="page", **options))


@pytest.fixture
def book(catalog):
    book = IncidentBook(clock=Clock(), catalog=read_catalog(catalog))
    book.ingest(stalled())
    return book


def only(book):
    return book.open_incidents()[0]


def names(rows):
    return [(row["name"], row["state"]) for row in rows]


def test_when_an_alert_opens_the_look_starts_and_the_change_waits(book):
    incident, remedies = only(book), book.remedies
    assert names(incident.remedies) == [("look", "APPROVED"), ("restart", "PROPOSED")]
    assert names(remedies.waiting()) == [("look", "APPROVED")]
    remedies.approve(incident.id, 2, "asha")
    assert names(remedies.waiting()) == [("look", "APPROVED"), ("restart", "APPROVED")]


def test_nobody_approves_an_own_proposal_and_two_means_two(book):
    incident, remedies = only(book), book.remedies
    number = remedies.propose(incident.id, "two", {}, "asha")["id"]
    for who in ("asha", "ASHA"):
        with pytest.raises(ValueError, match="someone else"):
            remedies.approve(incident.id, number, who)
    assert remedies.approve(incident.id, number, "ravi")["state"] == "PROPOSED"
    with pytest.raises(ValueError, match="someone else"):
        remedies.approve(incident.id, number, "ravi")
    assert remedies.approve(incident.id, number, "meera")["state"] == "APPROVED"


@pytest.mark.parametrize("name,params", [("nothing", {}), ("limit", {}), ("limit", {"change": "1; rm -rf /"}), ("limit", {"change": "-1"}),
                                         ("limit", {"change": 1}), ("limit", {"change": "1", "more": "2"}), ("restart", {})])
def test_a_wrong_or_repeated_proposal_is_refused(book, name, params):
    with pytest.raises(ValueError):
        book.remedies.propose(only(book).id, name, params, "asha")


def test_an_approval_runs_out_and_one_change_runs_at_a_time(book):
    incident, remedies = only(book), book.remedies
    remedies.approve(incident.id, 2, "asha")
    other = remedies.propose(incident.id, "limit", {"change": "7"}, "asha")["id"]
    remedies.approve(incident.id, other, "ravi")
    remedies.start(incident.id, 2, "runner")
    with pytest.raises(ValueError, match="another change"):
        remedies.start(incident.id, other, "runner")
    with pytest.raises(ValueError):
        remedies.start(incident.id, 2, "runner")  # Once only.
    remedies.finish(incident.id, 2, "runner", "DONE", "")
    book.clock.t += 30 * 60
    with pytest.raises(ValueError, match="EXPIRED"):
        remedies.start(incident.id, other, "runner")


def test_nothing_starts_after_the_incident_is_over_or_when_the_catalog_changed(book):
    incident, remedies = only(book), book.remedies
    remedies.approve(incident.id, 2, "asha")
    remedies.catalog["restart"] = {**remedies.catalog["restart"], "run": [["reboot"]]}
    with pytest.raises(ValueError, match="catalog has changed"):
        remedies.start(incident.id, 2, "runner")
    book.resolve(incident.id, "asha", "")
    assert remedies.waiting() == []
    with pytest.raises(ValueError):
        remedies.start(incident.id, 1, "runner")


def test_a_runner_that_vanishes_is_reported_once_and_blocks_nothing(book):
    incident, remedies = only(book), book.remedies
    remedies.approve(incident.id, 2, "asha")
    remedies.start(incident.id, 2, "runner")
    book.clock.t += 3600
    assert [event for event, _ in book.lost_remedies()] == ["remedy lost"] and book.lost_remedies() == []
    assert incident.remedies[1]["state"] == "LOST"
    assert remedies.finish(incident.id, 2, "runner", "DONE", "late")["state"] == "DONE"  # Late news is better than none.


@pytest.mark.parametrize("wrong", [
    {"run": ["reboot now"]}, {"run": []}, {"changes": "no"}, {"what": ""}, {"shell": True}, {"run": [["echo", "{tenant}"]]},
    {"params": {"group": ".*"}}, {"params": {"n": "("}}, {"approvals": 0}, {"changes": False, "undo": [["echo"]]}])
def test_a_wrong_catalog_is_refused(tmp_path, wrong):
    path = tmp_path / "c.yaml"
    path.write_text(yaml.safe_dump({"it": {"what": "w", "changes": True, "run": [["echo"]], **wrong}}), encoding="utf-8")
    with pytest.raises(ValueError):
        read_catalog(path)


def test_the_example_catalog_is_valid_and_names_real_alerts():
    known = (ROOT / "docs/alerts.md").read_text(encoding="utf-8")
    catalog = read_catalog(ROOT / "configs/remedies.example.yaml")
    assert all(f"`{name}`" in known for item in catalog.values() for name in item["alerts"])


def test_remedies_need_keys(catalog, tmp_path):
    with pytest.raises(ValueError, match="keys_file"):
        make_notifier({"state": None, "remedies": str(catalog), "channels": [{"type": "file", "path": "x"}]})


# The runner

def test_a_command_that_hangs_is_ended_and_no_secret_reaches_it(monkeypatch):
    async def exercise():
        monkeypatch.setenv("OPS_JIRA_TOKEN", "secret-token")
        worked, output = await command([PY, "-c", "import os; print(sorted(os.environ))"], 20)
        assert worked and "secret" not in output and "OPS_JIRA_TOKEN" not in output
        worked, output = await command([PY, "-c", "print('begin', flush=True); import time; time.sleep(60)"], 3)
        assert not worked and "stopped after 3 s" in output and "begin" in output
        worked, output = await command([PY, "-c", "print('x' * 100000)"], 20)
        assert worked and len(output) <= MAX_OUTPUT
        assert (await command(["no-such-program-here"], 5))[0] is False
    asyncio.run(exercise())


def test_what_does_not_help_is_undone(catalog, tmp_path, monkeypatch):
    monkeypatch.setattr(running, "CHECK_EVERY_S", 0.1)
    item = read_catalog(catalog)["limit"]
    state, output = asyncio.run(carry_out(item, {"change": "7"}))
    assert state == "UNDONE" and "still bad" in output
    assert (tmp_path / "done").read_text().split("\n")[:2] == ["limit 7", "undo 7"]
    assert asyncio.run(carry_out({**item, "undo": []}, {"change": "7"}))[0] == "FAILED"


def test_from_the_alert_to_the_repair_over_http(catalog, tmp_path):
    names_ = ("asha", "ravi", "alertmanager", "runner")
    (tmp_path / "keys").write_text("".join(line(n, {"alertmanager": "alerts", "runner": "runner"}.get(n, "operator"), n * 8) for n in names_))

    async def exercise():
        messages = Recorder()
        book = IncidentBook(catalog=read_catalog(catalog))
        notifier = Notifier([messages], book)
        async with serve(create_app(notifier, Keys(tmp_path / "keys", book.registry))) as url, aiohttp.ClientSession() as client:
            async def post(who, path, **body):
                async with client.post(url + path, json=body, headers={"Authorization": f"Bearer {who * 8}"}) as reply:
                    return reply.status, await reply.text()
            await post("alertmanager", "/alerts", **stalled())
            await asyncio.sleep(0.05)
            incident = only(book)
            base = f"/incidents/{incident.id}/remedies"
            worker = Runner(url, "runner" * 8, read_catalog(catalog))
            async with aiohttp.ClientSession(headers=worker.headers) as session:
                assert await worker.once(session) == 1 and await worker.once(session) == 0  # Only the look.
                assert not (tmp_path / "done").exists()
                assert (await post("runner", base + "/2/approve"))[0] == 403  # The runner cannot approve.
                assert (await post("alertmanager", base + "/2/approve"))[0] == 403
                assert (await post("asha", base + "/2/start"))[0] == 403  # And a person cannot act as the runner.
                assert (await post("asha", base + "/2/approve"))[0] == 200
                assert await worker.once(session) == 1 and await worker.once(session) == 0
                assert (tmp_path / "done").read_text() == "restart by asha\n"
                # A runner with another catalog refuses.
                assert (await post("asha", base, name="limit", params={"change": "7"}))[0] == 200
                assert (await post("asha", base + "/3/approve"))[0] == 409 and (await post("ravi", base + "/3/approve"))[0] == 200
                other = read_catalog(catalog)
                other["limit"]["run"] = [say("something else")]
                assert await Runner(url, "runner" * 8, other).once(session) == 0
                assert incident.remedies[2]["state"] == "APPROVED"
            await asyncio.sleep(0.05)
        assert [subject.split("]")[0] for subject, _ in messages.sent] == ["[INCIDENT OPEN", "[DIAGNOSIS", "[REMEDY FINISHED", "[APPROVAL NEEDED"]
        assert "Waits for approval: 2 restart" in messages.sent[0][1] and "all is well" in messages.sent[1][1]
        assert [row["state"] for row in incident.remedies] == ["DONE", "DONE", "APPROVED"]
    asyncio.run(exercise())
