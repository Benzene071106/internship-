"""The drill for a real Slack and Jira, against stand-ins."""
import asyncio

from aiohttp import web
import pytest

from scripts.connect_drill import drill, main
from stress.fake_jira import FakeJira
from stress.mock_vllm import serve


def run(monkeypatch, jira=None, slack_status=200, done="Done"):
    jira, messages, said = jira or FakeJira(), [], []

    async def slack(request):
        messages.append((await request.json())["text"])
        return web.Response(status=slack_status)

    async def work():
        app = web.Application()
        app.router.add_post("/services/very-secret", slack)
        async with serve(app) as hook, serve(jira.app()) as site:
            for name, value in {"SLACK": hook + "/services/very-secret", "USER": "me@example.com", "TOKEN": "very-secret"}.items():
                monkeypatch.setenv(name, value)
            return await drill({"channels": [{"type": "file", "path": "/nonexistent/x"}, {"type": "webhook", "style": "slack", "url_env": "SLACK"},
                                             {"type": "webhook", "style": "ntfy", "url_env": "PHONE"},
                                             {"type": "jira", "site": site, "project": "OPS", "user_env": "USER", "token_env": "TOKEN",
                                              "done_transition": done}]}, said.append)
    passed = asyncio.run(work())
    assert "very-secret" not in "\n".join(said)
    return passed, messages, jira.issues, said


def test_one_incident_goes_through_both_and_ends(monkeypatch):
    passed, messages, issues, said = run(monkeypatch)
    assert passed, said
    assert [text.split("]")[0] for text in messages] == ["[INCIDENT OPEN", "[RESOLVED"] and "OPS-1" in messages[0]
    assert len(issues) == 1 and issues["OPS-1"]["status"] == "Done"


@pytest.mark.parametrize("fault,expected", [({"jira": FakeJira(lambda: True)}, "Jira returned HTTP 503"), ({"slack_status": 404}, "webhook was removed"),
                                            ({"done": "Finished"}, "status: new")])
def test_each_fault_fails_and_says_why(monkeypatch, fault, expected):
    passed, _, issues, said = run(monkeypatch, **fault)
    assert not passed and expected in "\n".join(said) and said[-1].startswith("DRILL: FAIL") and len(issues) <= 1


def test_an_unfinished_config_sends_nothing(tmp_path, capsys):
    (tmp_path / "n.yaml").write_text("channels: [{type: webhook, style: slack, url_env: SLACK}]")
    assert main(["--config", str(tmp_path / "n.yaml")]) == 1 and "before anything was sent" in capsys.readouterr().err


def test_a_missing_secret_is_named_and_nothing_is_sent(tmp_path, capsys, monkeypatch):
    (tmp_path / "n.yaml").write_text("""channels:
  - {type: webhook, style: slack, url_env: SLACK}
  - {type: jira, site: "https://example.atlassian.net", project: OPS, user_env: USER_X, token_env: TOKEN_X, done_transition: Done}""")
    monkeypatch.setenv("SLACK", "http://127.0.0.1:9/x")
    monkeypatch.setenv("USER_X_FILE", str(tmp_path / "missing"))
    assert main(["--config", str(tmp_path / "n.yaml")]) == 1 and "USER_X_FILE" in capsys.readouterr().err
