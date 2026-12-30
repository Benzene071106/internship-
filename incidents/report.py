"""How reliable was the service, and how hard was it on the people? Read from the stored incidents.

    python -m incidents.report --config configs/notify.yaml --days 28

It reads the notifier's SQLite file, or with `shared_state` the database at OPS_DATABASE_URL, and changes nothing.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter, defaultdict
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from statistics import median
import sys
import time

from audit.secrets import read_secret
from incidents.notify import PAGES, load_config
from incidents.oncall import load

DAY, WEEK = 86400, 7 * 86400
AGAIN_S = 1800          # The same alert back this soon was not fixed.
REVIEW_S = 3 * DAY      # docs/on_call.md: a postmortem within three working days. Weekends are not left out here.
NIGHT, IN_WEEK = 2, 5   # docs/on_call.md: more pages than this for one person means that something needs fixing.


def read_rows(config):
    if config.get("shared_state"):
        import asyncpg

        async def fetch():
            database = await asyncpg.connect(read_secret("OPS_DATABASE_URL"), timeout=10)
            try:
                return [json.loads(row["data"]) for row in await database.fetch("SELECT data FROM incidents ORDER BY opened_at, id")]
            finally:
                await database.close()
        return asyncio.run(fetch())
    path = Path(config.get("state") or "")
    if not path.is_file():
        raise ValueError(f"there is no incident file at {path}")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as database:
        return [json.loads(data) for data, in database.execute("SELECT data FROM incidents ORDER BY opened_at, rowid")]


def spread(values):
    values = sorted(values)
    if not values:
        return None
    return {"median": median(values), "p90": values[min(len(values) - 1, int(0.9 * len(values)))], "count": len(values)}


def events(row, name):
    return [entry for entry in row["timeline"] if entry["event"] == name or entry["event"].startswith(name + ":")]


def summary(rows, begin, end, ack_s=300, schedule=None):
    """Incidents that opened from `begin` to `end`. A held page is one that a cause explained."""
    mine = [row for row in rows if begin <= row["opened_at"] < end]
    pages = [row for row in mine if row["severity"] in PAGES]
    rang = [row for row in pages if not row.get("held")]
    since = {row["id"]: row["opened_at"] if row.get("paged_at") is None else row["paged_at"] for row in rows}
    acked = [row["acked_at"] - since[row["id"]] for row in rang if row["acked_at"] is not None]
    last, again = {}, Counter()
    for row in rows:
        ended = last.get((row["alertname"], row["group"]))
        if ended is not None and begin <= row["opened_at"] < end and 0 <= row["opened_at"] - ended <= AGAIN_S:
            again[row["alertname"]] += 1
        last[row["alertname"], row["group"]] = row["resolved_at"]
    people, nights = defaultdict(list), Counter()
    for row in rang:
        for person in row.get("paged") or ():
            people[person].append(since[row["id"]])
            if schedule and not schedule.awake(since[row["id"]]):
                # A night belongs to the evening on which it began.
                nights[person, (schedule.local(since[row["id"]] - DAY / 2)).date().isoformat()] += 1
    return {
        "from": begin, "to": end, "incidents": len(mine), "pages": len(rang), "held": len(pages) - len(rang),
        "tickets": len(mine) - len(pages), "open": sum(row["status"] == "open" for row in mine),
        "ack_s": spread(acked), "resolve_s": spread(row["resolved_at"] - row["opened_at"] for row in mine if row["resolved_at"] is not None),
        "acked_in_time": sum(wait <= ack_s for wait in acked) / len(rang) if rang else None,
        "escalated": sum(any(e["who"] == "ack deadline" for e in row["timeline"]) for row in rang),
        "alerts": Counter(row["alertname"] for row in mine).most_common(), "again": again.most_common(),
        "remedies": Counter(entry["state"] for row in mine for entry in row.get("remedies") or () if entry["changes"]).most_common(),
        "people": {person: {"pages": len(times), "worst_week": max(sum(t <= other < t + WEEK for other in times) for t in times),
                            "worst_night": max((n for (who, _), n in nights.items() if who == person), default=0)}
                   for person, times in sorted(people.items())},
        "to_review": [row["id"] for row in rang if row["resolved_at"] is not None and end - row["resolved_at"] > REVIEW_S
                      and not events(row, "reviewed")]}


def minutes(seconds):
    return "-" if seconds is None else f"{seconds / 60:.1f} min"


def markdown(now, before):
    """This period beside the one before it."""
    def day(ts):
        return time.strftime("%Y-%m-%d", time.gmtime(ts))

    def line(name, show):
        return f"| {name} | {show(now)} | {show(before)} |"

    def part(key, which):
        return lambda s: minutes(s[key] and s[key][which])
    lines = [f"# Incidents, {day(now['from'])} to {day(now['to'])} (UTC)", "", "| | This period | The one before |", "|---|---:|---:|",
             line("Incidents", lambda s: s["incidents"]), line("Pages that rang", lambda s: s["pages"]),
             line("Pages held back, because their cause had rung", lambda s: s["held"]), line("Tickets", lambda s: s["tickets"]),
             line("Still open", lambda s: s["open"]),
             line("Time to acknowledge a page, median", part("ack_s", "median")), line("the same, slowest tenth", part("ack_s", "p90")),
             line("Pages acknowledged in time", lambda s: "-" if s["acked_in_time"] is None else f"{s['acked_in_time']:.0%}"),
             line("Pages that went on to the next person", lambda s: s["escalated"]),
             line("Time to resolve, median", part("resolve_s", "median")), line("the same, slowest tenth", part("resolve_s", "p90"))]
    again = dict(now["again"])
    if now["alerts"]:
        lines += ["", "## Which alerts", "", "| Alert | Incidents | Back within 30 minutes |", "|---|---:|---:|",
                  *(f"| {name} | {count} | {again.get(name, 0)} |" for name, count in now["alerts"])]
    if now["people"]:
        lines += ["", "## On call", "", "| Person | Pages | Most in 7 days | Most in one night |", "|---|---:|---:|---:|"]
        lines += [f"| {name} | {p['pages']} | {p['worst_week']} | {p['worst_night']} |" for name, p in now["people"].items()]
        tired = [name for name, p in now["people"].items() if p["worst_week"] > IN_WEEK or p["worst_night"] > NIGHT]
        if tired:
            lines += ["", f"**Too much for {', '.join(tired)}.** Fix an alert or the system before anything new is built."]
    if now["remedies"]:
        lines += ["", "## Remedies", "", *(f"- {state}: {count}" for state, count in now["remedies"])]
    if now["to_review"]:
        lines += ["", "## Postmortems that are due", "", *(f"- {name}" for name in now["to_review"])]
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", required=True, type=Path, help="the notifier's YAML")
    parser.add_argument("--days", type=int, default=28)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.days < 1:
        parser.error("--days must be at least 1")
    try:
        config = {"state": "out/incidents.sqlite", **load_config(args.config)}
        schedule = None
        if config.get("oncall"):
            schedule = load(config["oncall"], {item.get("person") for item in config.get("channels") or []})
        rows = read_rows(config)
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.error(str(error))
    end, ack_s = time.time(), schedule.steps[1][0] if schedule and len(schedule.steps) > 1 else float(config.get("escalate_after_s", 300))
    now, before = (summary(rows, end - n * args.days * DAY, end - (n - 1) * args.days * DAY, ack_s, schedule) for n in (1, 2))
    sys.stdout.write(json.dumps({"now": now, "before": before}, indent=2) + "\n" if args.json else markdown(now, before))


if __name__ == "__main__":
    main()
