"""A stand-in for the few Jira calls that incidents/jira.py makes. It proves our side of the talk, not Jira's."""
import re

from aiohttp import web


class FakeJira:
    def __init__(self, broken=lambda: False):
        self.issues, self.broken, self.calls, self.lose_next_answer = {}, broken, [], False

    def app(self):
        async def check(request, handler):
            self.calls.append((request.method, request.path))
            if self.broken():
                raise web.HTTPServiceUnavailable
            if not request.headers.get("Authorization", "").startswith(("Basic ", "Bearer ")):
                raise web.HTTPUnauthorized
            return await handler(request)

        async def search(request):
            label = re.search(r'labels = "([^"]+)"', request.query["jql"])[1]
            return web.json_response({"issues": [{"key": key} for key, issue in self.issues.items() if label in issue["labels"]][:1]})

        async def create(request):
            fields = (await request.json())["fields"]
            if not {"project", "issuetype", "summary"} <= set(fields) or not isinstance(fields["description"], str):
                raise web.HTTPBadRequest
            key = f"{fields['project']['key']}-{len(self.issues) + 1}"
            self.issues[key] = {**fields, "comments": [], "status": "To Do"}
            if self.lose_next_answer:
                self.lose_next_answer = False
                raise web.HTTPGatewayTimeout
            return web.json_response({"key": key}, status=201)

        async def show(request):
            issue = self.issues[request.match_info["key"]]
            return web.json_response({"fields": {"labels": issue["labels"], "comment": {"total": len(issue["comments"])},
                                                 "status": {"statusCategory": {"key": "done" if issue["status"] == "Done" else "new"}}}})

        async def comment(request):
            self.issues[request.match_info["key"]]["comments"].append((await request.json())["body"])
            return web.json_response({}, status=201)

        async def transitions(request):
            issue = self.issues[request.match_info["key"]]
            if request.method == "GET":
                return web.json_response({"transitions": [{"id": "31", "name": "Done"}] if issue["status"] != "Done" else []})
            if (await request.json())["transition"]["id"] != "31":
                raise web.HTTPBadRequest
            issue["status"] = "Done"
            return web.Response(status=204)
        app = web.Application(middlewares=[web.middleware(check)])
        app.router.add_get("/rest/api/2/search/jql", search)
        app.router.add_get("/rest/api/2/search", search)
        app.router.add_post("/rest/api/2/issue", create)
        app.router.add_get("/rest/api/2/issue/{key}", show)
        app.router.add_post("/rest/api/2/issue/{key}/comment", comment)
        app.router.add_route("*", "/rest/api/2/issue/{key}/transitions", transitions)
        return app
