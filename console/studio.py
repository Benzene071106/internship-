"""Digital Twin Studio: compare Gateway policies for several teams, propose one, and approve it.

    CONSOLE_GATEWAY_CONFIG   The Gateway's gateway.yaml, read only. Without it nothing can be proposed.

The Console decides and records. It never writes the Gateway's file: `python -m twinloop change apply` does, on the
Gateway's host, with the same history: the file CONSOLE_AUDIT, or with --database the database of several Consoles.
"""
import asyncio
import json
import os
from pathlib import Path

from aiohttp import web

ROOT = Path(__file__).resolve().parents[1]
SHOWN = 20  # changes in the list


def server_model():
    from console.server import history
    from twinloop.mechanism import Mechanism
    from twinloop.models import Models

    serving = json.loads((ROOT / "configs/serving_b200.json").read_text(encoding="utf-8"))
    return Models(history(), Mechanism.from_config(serving))


def changes(models):
    from twinloop.policy_changes import Changes

    path = os.environ.get("CONSOLE_GATEWAY_CONFIG")
    return Changes(models.store, models.mechanism.mechanism_id, Path(path) if path else None)


def overview():
    from twinloop.studio import model_status

    models = server_model()
    book = changes(models)
    today = book.current() if book.gateway else None
    return {"model": model_status(models, models.config), "changes": book.all()[::-1][:SHOWN],
            "can_propose": today is not None, "today": today}


def run_comparison(teams, policies):
    from twinloop.policy_sim import Policy
    from twinloop.studio import compare_policies

    models = server_model()
    book = changes(models)
    if any(policy.name == "today" for policy in policies):
        raise ValueError("'today' is the name of the present policy")
    today = Policy.from_settings("today", book.current() if book.gateway else {})
    return compare_policies(models, models.config, teams, [today, *policies])


async def simulated(teams, policies):
    return await asyncio.to_thread(run_comparison, teams, policies)


async def one_at_a_time(request, teams, policies):
    """A simulation takes a processor for seconds, so there is never more than one."""
    lock = request.app["studio"]
    if lock.locked():
        raise web.HTTPTooManyRequests(text="another simulation is running: try again in a few seconds", headers={"Retry-After": "5"})
    async with lock:
        return await simulated(teams, policies)


def handler(action):
    """Turn a wrong input into a 400 with one line of text."""
    async def handle(request):
        try:
            return web.json_response(await action(request))
        except (ValueError, KeyError, TypeError, RecursionError) as error:
            from pydantic import ValidationError
            if isinstance(error, ValidationError):
                first = error.errors()[0]
                text = f"{'.'.join(map(str, first['loc']))}: {first['msg']}"
            else:
                text = str(error) if type(error) is ValueError else "Invalid request"
            raise web.HTTPBadRequest(text=text) from None
    return handle


def decision_maker(request):
    """Whose name stands in the history. A bare token has no lasting identity, so its owner could approve an own proposal."""
    if request["who"] is None:
        raise web.HTTPForbidden(text="sign in at /login to propose or approve")
    return request["who"]


async def studio(request):
    found = await asyncio.to_thread(overview)
    if request["session"]:
        found["csrf"] = request["session"].csrf  # The page needs it to send anything. Other sites cannot read this answer.
    return found


async def compare(request):
    from twinloop.studio import parse_scenario

    data = json.loads(request.query["scenario"])
    if isinstance(data, dict):
        data.pop("policy", None)
    return await one_at_a_time(request, *parse_scenario(data))


async def propose(request):
    """The verdict that goes into the history is always computed here, never taken from the page."""
    from twinloop.studio import parse_scenario

    who, data = decision_maker(request), await request.json()
    if not isinstance(data, dict) or not isinstance(data.get("policy"), str):
        raise ValueError("name the policy to propose")
    name = data.pop("policy")
    teams, policies = parse_scenario(data)
    chosen = [policy for policy in policies if policy.name == name]
    if not chosen:
        raise ValueError("the scenario does not have this policy")
    book = changes(server_model())
    if book.gateway is None:
        raise ValueError("the Console does not know the Gateway's settings (CONSOLE_GATEWAY_CONFIG)")
    found = await one_at_a_time(request, teams, chosen)
    report = next(r for r in found["policies"] if r["policy"]["name"] == name)
    number = await asyncio.to_thread(book.propose, chosen[0], {**report, "scenario": found["scenario"], "model": found["model"]}, who)
    await request.app["auth"].audit.record(request["key"].actor, "policy_proposed", "ok")
    return {"change": number, "verdict": report["verdict"], "reason": report["reason"]}


async def decide(request):
    who, data = decision_maker(request), await request.json()
    if (not isinstance(data, dict) or type(data.get("change")) is not int or type(data.get("approve")) is not bool
            or not isinstance(data.get("reason", ""), str)):
        raise ValueError("change must be a number, approve true or false, and reason a text")
    book = changes(server_model())
    step = book.approve if data["approve"] else book.reject
    await asyncio.to_thread(step, data["change"], who, data.get("reason"))
    await request.app["auth"].audit.record(request["key"].actor, "policy_approved" if data["approve"] else "policy_rejected", "ok")
    return {"change": data["change"], "state": (await asyncio.to_thread(book.get, data["change"]))["state"]}


def add_routes(app, auth):
    app["studio"], app["auth"] = asyncio.Lock(), auth
    app.router.add_get("/api/studio", handler(studio), name="studio", allow_head=False)
    app.router.add_get("/api/studio/compare", handler(compare), name="studio_compare", allow_head=False)
    app.router.add_post("/api/studio/propose", handler(propose), name="studio_propose")
    app.router.add_post("/api/studio/decide", handler(decide), name="studio_decide")
