"""python -m twinloop: policies, their approval, and the server model behind them. See docs/twin_lifecycle.md."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import getpass
import json
from pathlib import Path
import sys
from time import time
import urllib.error
import urllib.request

import yaml

from enginesim import Engine
from audit.secrets import read_secret
from twinloop.audit import AuditFilter, SQLiteAuditStore, TABLES
from twinloop.drift import load_drift_config
from twinloop.incident import WINDOW_S as INCIDENT_S, advise, explain
from twinloop.mechanism import Mechanism
from twinloop.models import Models, refit
from twinloop.policy_changes import Changes, read_settings
from twinloop.policy_sim import Policy
from twinloop.shadow import MIN_REQUESTS, WINDOW_S, answered
from twinloop.studio import compare_policies, load_scenario, watch
from twinloop.telemetry import doubts, read_log

ROOT = Path(__file__).resolve().parents[1]
REVIEWED = ROOT / "configs/serving_b200.json"
DRIFTED = 3  # exit status of `shadow`, so that a scheduled check can tell drift from an error


def show(check: dict) -> str:
    if check["point"] is None:
        return "nothing served"
    text = f"{check['point']:.2f} ({check['lower']:.2f} to {check['upper']:.2f}) s"
    return text + (f", target {check['target_s']:g}" if check["target_s"] else "")


def table(found: dict) -> str:
    model = found["model"]
    lines = [f"MODELED, not measured. Server model: {model['version'] or model['source']}, shadow state {model['state']}"
             + (f", {model['coverage']:.0%} of {model['pairs']} real windows inside its range" if "coverage" in model else ""), "",
             "| Policy | Verdict | Team | First token p95 | Between tokens p95 | Served |", "|---|---|---|---|---|---|"]
    for report in found["policies"]:
        name, verdict = report["policy"]["name"], report["verdict"]
        for team, checks in report["teams"].items() or [("-", None)]:
            cells = "- | - | -" if checks is None else (
                f"{show(checks['ttft'])} | {show(checks['itl'])} | {checks['served']['lower']:.0%} to {checks['served']['upper']:.0%}")
            lines.append(f"| {name} | {verdict} | {team} | {cells} |")
    lines += ["", *(f"{r['policy']['name']}: {r['reason']}" for r in found["policies"]), "",
              f"Best: {found['best']}" if found["best"] else "No policy keeps every promise."]
    return "\n".join(lines)


def scenario_with_today(args) -> tuple[dict, list[Policy]]:
    teams, policies = load_scenario(args.scenario.read_text(encoding="utf-8"))
    settings = read_settings(args.gateway.read_text(encoding="utf-8")) if args.gateway else {}
    if any(p.name == "today" for p in policies):
        raise ValueError("'today' is the name of the present policy")
    return teams, [Policy.from_settings("today", settings), *policies]


def do_compare(args, store, models):
    found = compare_policies(models, args.live, *scenario_with_today(args))
    print(json.dumps(found, indent=2, allow_nan=False) if args.json else table(found))


def do_change(args, store, models):
    changes = Changes(store, models.mechanism.mechanism_id, getattr(args, "gateway", None))
    if args.action == "list":
        for change in changes.all():
            print(f"{change['id']:>4}  {change['state']:<12} {change['policy']}  [{change['report']['verdict']}]")
            for step in change["steps"]:
                print(f"        {step['action']} by {step['by']}" + (f": {step['reason']}" if step["reason"] else ""))
    elif args.action == "propose":
        teams, policies = scenario_with_today(args)
        chosen = next((p for p in policies[1:] if p.name == args.policy), None)
        if chosen is None:
            raise ValueError(f"the scenario has no policy {args.policy!r}")
        found = compare_policies(models, args.live, teams, [chosen])
        report = {**found["policies"][0], "scenario": found["scenario"], "model": found["model"]}
        number = changes.propose(chosen, report, args.by)
        print(f"Proposed as change {number}: {report['verdict']}, {report['reason']}. Someone else must approve it.")
    else:
        number = args.number
        {"approve": changes.approve, "reject": changes.reject, "apply": changes.apply, "rollback": changes.roll_back}[args.action](
            number, args.by, args.reason)
        print(f"Change {number} is now {changes.get(number)['state']}."
              + (" Restart the Gateway to use the new settings." if args.action in ("apply", "rollback") else ""))


def do_advise(args, store, models):
    """Propose a limit for the team that overloads the server and, with --incident, ask the notifier for an approval."""
    changes = Changes(store, models.mechanism.mechanism_id, args.gateway)
    targets = {name: float(target["ttft_p95_s"]) for name, target in
               yaml.safe_load(args.slos.read_text(encoding="utf-8"))["targets"].items() if "ttft_p95_s" in target}
    rows, holes = read_log([args.log])
    if doubt := doubts(rows, holes, args.window, time() if args.incident else None):
        raise ValueError(f"no advice from this log: {doubt}")
    found = advise(models, args.live, rows, changes.current(), targets, args.window)
    text, chosen = explain(found), found["chosen"]
    print(text)
    if not chosen:
        return 0
    report = {"verdict": chosen["verdict"], "reason": text, "policy": {"name": chosen["policy"].name, **chosen["policy"].settings()},
              "teams": {}, "scenario": {}}
    number = changes.propose(chosen["policy"], report, args.by)
    print(f"Proposed as change {number}. Someone else must approve it.")
    if args.incident:
        ask(args, {"name": args.remedy, "params": {"change": str(number)}, "note": text})
        print("The notifier has asked the people on call.")


def ask(args, body):
    request = urllib.request.Request(
        f"{args.url.rstrip('/')}/incidents/{args.incident}/remedies", json.dumps(body).encode(), {
            "Content-Type": "application/json", "Authorization": f"Bearer {args.key_file.read_text(encoding='utf-8').strip()}"})
    try:
        with urllib.request.urlopen(request, timeout=10):
            pass
    except urllib.error.HTTPError as error:
        raise ValueError(f"the notifier refused ({error.code}): {error.read(500).decode('utf-8', 'replace')}") from None


def do_shadow(args, store, models):
    rows, holes = read_log(args.logs)
    if holes:
        print(f"the log is not complete in {len(holes)} places, the first at {holes[0].start:.0f} ({holes[0].why}). "
              "The windows there are not judged.", file=sys.stderr)
    status = watch(models, answered(rows), args.by, args.out, live_config=args.live, window_s=args.window,
                   min_requests=args.min_requests, policy=queue_of(args), holes=holes)
    print(json.dumps(status, indent=2))
    return DRIFTED if status["state"] == "DRIFT" else 0


def queue_of(args) -> Policy:
    return Policy.from_settings("today", read_settings(args.gateway.read_text(encoding="utf-8"))) if args.gateway else Policy()


def do_model(args, store, models):
    if args.action == "list":
        for version, model in models.all().items():
            print(f"{'*' if model['active'] else ' '} {version}  registered by {model['by']}, {len(model['evidence'])} evidence files"
                  + (f", {'beat' if model['shadow']['better'] else 'did not beat'} {model['shadow']['against']}" if model["shadow"] else ""))
    elif args.action == "register":
        engine = Engine(**json.loads(args.engine.read_text(encoding="utf-8"))) if args.engine else Engine()
        print(f"Registered version {models.register(engine, args.by, args.evidence)}")
    elif args.action == "activate":
        models.activate(args.version, args.by, args.reason)
        print(f"{args.version} is now in use.")
    elif args.action == "rollback":
        print(f"{models.roll_back(args.by, args.reason)} is in use again.")
    else:
        rows, holes = read_log(args.logs)
        found = refit(models, answered(rows), load_drift_config(), args.by, window_s=args.window,
                      min_requests=args.min_requests, policy=queue_of(args), holes=holes)
        print(f"Registered version {found['version']} : steps take {found['scale']:.2f} times as long. Median error on later traffic "
              f"{found['old']['median_ape']:.1%} before, {found['new']['median_ape']:.1%} after. "
              + ("It may be activated." if found["better"] else "Not better: it cannot be activated."))


def do_history(args, store, models):
    for record in store.query(AuditFilter(kind=args.kind, subject=args.subject)):
        print(json.dumps(asdict(record), sort_keys=True))


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="python -m twinloop", description=__doc__)
    top.add_argument("--audit", type=Path, default=ROOT / "out/twin/audit.sqlite", help="history of all decisions")
    top.add_argument("--database", action="store_true", help="use the history of several Consoles, at OPS_DATABASE_URL, instead of --audit")
    top.add_argument("--serving", type=Path, default=REVIEWED, help="the live server's configuration; it must be the reviewed one")
    commands = top.add_subparsers(dest="command", required=True)

    def add(parent, name, run, *options):
        sub = parent.add_parser(name)
        sub.set_defaults(run=run)
        for option in options:
            option(sub)
        return sub

    def by(sub):
        sub.add_argument("--by", default=getpass.getuser(), help="your name, as it will stand in the history")

    def gateway(sub):
        sub.add_argument("--gateway", type=Path, help="the Gateway's gateway.yaml")

    def reason(sub):
        sub.add_argument("--reason")

    def scenario(sub):
        sub.add_argument("scenario", type=Path)

    def logs(sub):
        sub.add_argument("logs", type=Path, nargs="+", help="the Gateway's request logs")
        sub.add_argument("--window", type=float, default=WINDOW_S, help="seconds")
        sub.add_argument("--min-requests", type=int, default=MIN_REQUESTS)

    add(commands, "compare", do_compare, scenario, gateway).add_argument("--json", action="store_true")
    change = commands.add_parser("change").add_subparsers(dest="action", required=True)
    add(change, "list", do_change)
    add(change, "propose", do_change, scenario, gateway, by).add_argument("policy", help="its name in the scenario")
    for name in ("approve", "reject", "apply", "rollback"):
        add(change, name, do_change, gateway, by, reason).add_argument("number", type=int)
    advice = add(commands, "advise", do_advise, by)
    advice.add_argument("log", type=Path, help="the Gateway's request log")
    advice.add_argument("--gateway", type=Path, required=True, help="the Gateway's gateway.yaml")
    advice.add_argument("--slos", type=Path, default=ROOT / "configs/slos.yaml")
    advice.add_argument("--window", type=float, default=INCIDENT_S, help="seconds at the end of the log")
    advice.add_argument("--incident", help="ID of the open incident, to ask for an approval there")
    advice.add_argument("--remedy", default="limit-tenant", help="its name in the remedy catalog")
    advice.add_argument("--url", default="http://127.0.0.1:8010", help="the notifier")
    advice.add_argument("--key-file", type=Path, help="your notifier key; --by must be the name of this key")
    add(commands, "shadow", do_shadow, logs, gateway, by).add_argument("--out", type=Path, default=ROOT / "out/twin")
    model = commands.add_parser("model").add_subparsers(dest="action", required=True)
    add(model, "list", do_model)
    register = add(model, "register", do_model, by)
    register.add_argument("--engine", type=Path, help="JSON with the simulator's constants; the reviewed ones if left out")
    register.add_argument("--evidence", type=Path, nargs="*", default=[])
    add(model, "refit", do_model, logs, gateway, by)
    add(model, "activate", do_model, by, reason).add_argument("version")
    add(model, "rollback", do_model, by).add_argument("--reason", required=True)
    history = add(commands, "history", do_history)
    history.add_argument("--kind", choices=TABLES)
    history.add_argument("--subject")
    return top


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    if args.command == "advise" and args.incident and not args.key_file:
        parser().error("--incident needs --key-file")
    try:
        args.live = json.loads(args.serving.read_text(encoding="utf-8"))
        if args.database:
            from twinloop.postgres_audit import PostgresAuditStore
            if not (url := read_secret("OPS_DATABASE_URL")):
                raise ValueError("--database needs OPS_DATABASE_URL or OPS_DATABASE_URL_FILE")
            store = PostgresAuditStore(url)
        else:
            args.audit.parent.mkdir(parents=True, exist_ok=True)
            store = SQLiteAuditStore(args.audit)
        mechanism = Mechanism.from_config(json.loads(REVIEWED.read_text(encoding="utf-8")))
        return args.run(args, store, Models(store, mechanism)) or 0
    except (OSError, ValueError, TypeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
