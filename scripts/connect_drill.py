"""One harmless incident through your real Slack and Jira. Setup: docs/connect_slack_jira.md.

    python -m scripts.connect_drill --config configs/notify.yaml

It opens a test incident, posts it to Slack, creates one Jira issue, resolves the incident, and asks Jira whether the issue is really
closed. It uses the channels of the notifier. It rings no phone, sends no e-mail, stores nothing and never prints a secret.
Exit code: 0 pass, 1 fail.
"""
import argparse
import asyncio
from base64 import b64encode
import sys

import aiohttp

from audit.secrets import read_secret
from incidents.jira import JiraChannel
from incidents.notify import IncidentBook, WebhookChannel, build_channels, load_config, render

HINTS = {"400": "Jira does not know this project key or issue type, or the project asks for more fields",
         "401": "the e-mail address or the API token is wrong, or the token has expired",
         "403": "the account may not do this", "404": "the address is wrong, or the webhook was removed"}


async def look(jira, incident):
    """What Jira itself says: (labels, status category, number of comments, issues with this incident's label)."""
    login = b64encode(f"{read_secret(jira.user_env)}:{read_secret(jira.token_env)}".encode()).decode()
    async with aiohttp.ClientSession(headers={"Authorization": f"Basic {login}"}, timeout=aiohttp.ClientTimeout(total=10)) as session:
        fields = (await jira.call(session, "GET", f"/issue/{incident.ticket}", params={"fields": "labels,status,comment"}))["fields"]
        for _ in range(10):  # Jira's search can lag by some seconds.
            found = await jira.call(session, "GET", "/search/jql", params={
                "jql": f'project = "{jira.project}" AND labels = "ops-{incident.id}"', "fields": "key", "maxResults": "5"})
            if found["issues"]:
                break
            await asyncio.sleep(3)
    return fields["labels"], fields["status"]["statusCategory"]["key"], fields["comment"]["total"], len(found["issues"])


async def drill(config, say=print):
    channels = build_channels({"channels": [item for item in config.get("channels") or [] if item.get("type") == "jira"
                                            or (item.get("type"), item.get("style", "slack")) == ("webhook", "slack")]})
    slack, jira = ([channel for channel in channels if isinstance(channel, kind)] for kind in (WebhookChannel, JiraChannel))
    if len(slack) != 1 or len(jira) != 1 or not jira[0].user_env or not jira[0].done:
        raise ValueError("the config needs one Slack webhook, and one Jira channel with user_env and done_transition")
    for name in (slack[0].url_env, jira[0].user_env, jira[0].token_env):
        if not (read_secret(name) or "").strip():
            raise ValueError(f"no secret found: set {name}_FILE to the file that holds it")
    passed, book, incident = True, IncidentBook(), None

    def result(ok, text):
        nonlocal passed
        passed = passed and ok
        say(f"{'PASS' if ok else 'FAIL'}  {text}")

    for status, words in (("firing", "opened"), ("resolved", "resolved")):
        (event, incident), = book.ingest({"alerts": [{"status": status, "fingerprint": "drill", "annotations": {"summary": "This is a drill. Nothing is wrong."},
                                                      "labels": {"alertname": "ConnectDrill", "group": "drill", "severity": "ticket"}}]})
        for name, channel in (("Jira", jira[0]), ("Slack", slack[0])):  # Jira first, so that Slack can name the ticket.
            if name == "Jira" and status == "resolved" and not incident.ticket:
                continue  # Do not create the ticket now.
            why = ""
            try:
                await channel.send(*render(event, incident), incident)
            except RuntimeError as error:  # Ours: it holds no address.
                why = f": {error}. {HINTS.get(str(error)[-3:], '')}"
            except Exception as error:  # Others can hold the secret webhook address.
                why = f": {type(error).__name__}, is the address right and the internet there?"
            result(not why, f"{name} took the message that the incident is {words}{why}")
    if incident.ticket:
        try:
            labels, state, comments, count = await look(jira[0], incident)
            result(f"ops-{incident.id}" in labels and count == 1, f"Jira has exactly one ticket for it: {incident.ticket} (found {count})")
            result(state == "done" and comments >= 1, f"Jira says that {incident.ticket} is closed, with a comment (status: {state}, comments: {comments})")
        except Exception as error:
            result(False, f"Jira could not be asked about the ticket ({type(error).__name__})")
    say(("DRILL: PASS. Now look at Slack: there must be two messages, INCIDENT OPEN and RESOLVED." if passed else "DRILL: FAIL")
        + (f" You may delete the ticket {incident.ticket}." if incident.ticket else ""))
    return passed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", required=True)
    args = parser.parse_args(argv)
    try:
        return 0 if asyncio.run(drill(load_config(args.config))) else 1
    except (OSError, ValueError, KeyError) as error:
        print(f"DRILL: FAIL before anything was sent: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
