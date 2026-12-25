"""The Jira channel against a stand-in. No real Jira has been used."""
import asyncio

import pytest

from incidents import notify
from incidents.jira import JiraChannel
from stress.fake_jira import FakeJira
from stress.mock_vllm import serve
from test_incident_notify import Clock, alert, payload


@pytest.fixture(autouse=True)
def credentials(monkeypatch):
    monkeypatch.setenv("OPS_JIRA_USER", "ops@example.com")
    monkeypatch.setenv("OPS_JIRA_TOKEN", "secret-token")


def config(url, **options):
    return {"channels": [{"type": "jira", "site": url, "project": "OPS", "user_env": "OPS_JIRA_USER", "token_env": "OPS_JIRA_TOKEN",
                          "done_transition": "Done", **options}]}


def exercise(jira, story, **options):
    async def work():
        async with serve(jira.app()) as url:
            book = notify.IncidentBook(clock=Clock())
            await story(book, notify.Notifier(notify.build_channels(config(url, **options)), book, retries=2, backoff_s=0))
            return book
    return asyncio.run(work())


def test_one_issue_follows_the_incident_from_open_to_closed():
    jira = FakeJira()

    async def story(book, notifier):
        await notifier.handle(payload(alert(severity="ticket", summary="queue grows")))
        await notifier.handle(payload(alert(severity="page")))
        await notifier.handle(payload(alert(severity="page", status="resolved")))
    book = exercise(jira, story)
    (key, issue), = jira.issues.items()
    incident, = book.by_id.values()
    assert incident.ticket == key == "OPS-1" and "queue grows" in issue["description"]
    assert issue["labels"] == ["ops-incident", f"ops-{incident.id}"] and issue["status"] == "Done"
    assert [comment.split("]")[0] for comment in issue["comments"]] == ["[INCIDENT ESCALATED", "[RESOLVED"]
    assert "Ticket: OPS-1" in notify.render("resolved", incident)[1]


def test_an_answer_that_got_lost_does_not_make_a_second_issue():
    jira = FakeJira()
    jira.lose_next_answer = True

    async def story(_, notifier):
        await notifier.handle(payload(alert(severity="page")))
        await asyncio.gather(notifier.handle(payload(alert(name="Other", severity="page", fp="o"))),
                             notifier.handle(payload(alert(name="Other", severity="page", fp="o", status="resolved"))))
    exercise(jira, story)
    assert len(jira.issues) == 2 and jira.issues["OPS-2"]["status"] == "Done"


def test_a_restart_finds_the_issue_again():
    jira = FakeJira()

    async def story(book, notifier):
        await notifier.handle(payload(alert(severity="page")))
        incident, = book.open_incidents()
        incident.ticket, incident.unsent = "", {"*": "opened"}  # Killed before the key was stored.
        await notifier.retry()
        assert incident.ticket == "OPS-1"
    exercise(jira, story)
    assert len(jira.issues) == 1


def test_jira_down_is_made_up_for_later():
    down = [True]
    jira = FakeJira(lambda: down[0])

    async def story(book, notifier):
        await notifier.handle(payload(alert(severity="page")))
        incident, = book.open_incidents()
        assert not jira.issues and list(incident.unsent.values()) == ["opened"]
        down[0] = False
        await notifier.retry()
        assert incident.ticket == "OPS-1" and not incident.unsent
    exercise(jira, story)


def test_data_center_uses_a_personal_token_and_the_older_search():
    jira = FakeJira()

    async def story(_, notifier):
        await notifier.handle(payload(alert(severity="page")))
    exercise(jira, story, user_env="")
    assert jira.calls == [("GET", "/rest/api/2/search"), ("POST", "/rest/api/2/issue")]


@pytest.mark.parametrize("site,project", [("http://jira.example.com", "OPS"), ("https://user:pw@x.example", "OPS"),
                                          ("https://x.example/other", "OPS"), ("https://x.example", 'OPS" OR 1=1')])
def test_the_token_only_goes_to_a_plain_https_site(site, project):
    with pytest.raises(ValueError):
        JiraChannel(site, project, "OPS_JIRA_TOKEN")


def test_the_test_page_makes_no_ticket(tmp_path):
    (tmp_path / "n.yaml").write_text(f"channels: [{{type: file, path: '{(tmp_path / 'log').as_posix()}'}}, {{type: jira, site: "
                                     "'https://x.example', project: OPS, token_env: OPS_JIRA_TOKEN}]", encoding="utf-8")
    assert notify.main(["--config", str(tmp_path / "n.yaml"), "--test"]) == 0
