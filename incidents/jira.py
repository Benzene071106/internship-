"""Keep one Jira issue for each incident: opened with it, commented when something happens, closed when it resolves.

Works with Jira Cloud (user_env and token_env: an account's e-mail address and API token) and with Jira Data Center
(token_env alone: a personal access token). Plain text goes through version 2 of the REST API, which both have.
The issue carries the label ops-<incident id>. It is looked up before one is created, so that a retry or a restart
finds the first one. Cloud's search can lag by some seconds, so a crash in just that moment can still leave two.
"""
import asyncio
from base64 import b64encode
import json
import re

from audit.secrets import read_secret, secret_file


class JiraChannel:
    def __init__(self, site, project, token_env, user_env="", issue_type="Task", done_transition="", timeout_s=10.0):
        if not re.fullmatch(r"https://[^/@?#]+/?|http://(127\.0\.0\.1|localhost)(:\d+)?/?", site):
            raise ValueError("the Jira site must look like https://example.atlassian.net")
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", project):
            raise ValueError("the Jira project must be a project key, such as OPS")
        self.api, self.project, self.issue_type = site.rstrip("/") + "/rest/api/2", project, issue_type
        self.user_env, self.token_env, self.done, self.timeout_s = user_env, token_env, done_transition, timeout_s
        for name in filter(None, (user_env, token_env)):
            secret_file(name)
        self.turn = asyncio.Lock()  # Two events of one incident must not both create the issue.

    async def call(self, session, method, path, **options):
        async with session.request(method, self.api + path, allow_redirects=False, **options) as reply:
            if reply.status >= 300:
                raise RuntimeError(f"Jira returned HTTP {reply.status}")
            body = await reply.read()
            return json.loads(body) if body else {}

    async def find(self, session, label):
        found = await self.call(session, "GET", "/search/jql" if self.user_env else "/search", params={
            "jql": f'project = "{self.project}" AND labels = "{label}" ORDER BY created ASC', "fields": "key", "maxResults": "1"})
        return found["issues"][0]["key"] if found.get("issues") else ""

    async def send(self, subject, text, incident):
        import aiohttp

        token = read_secret(self.token_env)
        user = read_secret(self.user_env) if self.user_env else None
        if not token or (self.user_env and not user):
            raise RuntimeError("the Jira credentials are not set")
        headers = {"Authorization": f"Basic {b64encode(f'{user}:{token}'.encode()).decode()}" if user else f"Bearer {token}"}
        async with self.turn, aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self.timeout_s), headers=headers) as session:
            label, created = f"ops-{incident.id}", False
            if not incident.ticket:
                incident.ticket = await self.find(session, label)
            if not incident.ticket:
                made = await self.call(session, "POST", "/issue", json={"fields": {
                    "project": {"key": self.project}, "issuetype": {"name": self.issue_type}, "summary": " ".join(subject.split())[:250],
                    "description": text, "labels": ["ops-incident", label]}})
                incident.ticket, created = made["key"], True
            if not created:
                await self.call(session, "POST", f"/issue/{incident.ticket}/comment", json={"body": text})
            if incident.status == "resolved" and self.done:
                await self.close(session, incident.ticket)

    async def close(self, session, key):
        """Move the issue with the configured transition, if its workflow offers that now. It may be closed already."""
        offered = (await self.call(session, "GET", f"/issue/{key}/transitions"))["transitions"]
        for transition in offered:
            if transition["name"].casefold() == self.done.casefold():
                await self.call(session, "POST", f"/issue/{key}/transitions", json={"transition": {"id": transition["id"]}})
                return
