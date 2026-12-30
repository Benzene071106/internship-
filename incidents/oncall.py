"""Who is paged, and when. Read from a YAML file such as configs/oncall.example.yaml, and read again when it changes.

A turn starts at the same local time every `days` days. `steps` says who else is paged while nobody acknowledges.
A wrong file at the start is an error. A file that becomes wrong later is reported and the previous one stays in force.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

import yaml

from incidents.auth import version

ROLES = ("on_call", "second", "everyone")


def _keys(item, needed, optional=()):
    if not isinstance(item, dict) or set(needed) - set(item) or set(item) - {*needed, *optional}:
        raise ValueError(f"expected {', '.join(needed)}" + (f" and perhaps {', '.join(optional)}" if optional else ""))
    return item


def _local(value, zone):
    """A time in the file is local time. YAML may have read it as a datetime already."""
    value = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    if value.tzinfo:
        raise ValueError(f"write times without an offset, they are in {zone.key}")
    return value


def _positive(value, name):
    if type(value) not in (int, float) or not 0 < value < float("inf"):
        raise ValueError(f"{name} must be a positive number")
    return value


class Schedule:
    def __init__(self, data):
        _keys(data, ("timezone", "people", "start"), ("days", "steps", "repeat_minutes", "swaps", "hours"))
        try:
            self.zone = ZoneInfo(data["timezone"])
        except (OSError, TypeError, ValueError, KeyError):
            raise ValueError(f"unknown timezone {data['timezone']!r}, or this machine has no time zone data") from None
        self.people = data["people"]
        if (not isinstance(self.people, list) or not self.people or not all(isinstance(p, str) and p for p in self.people)
                or len(set(self.people)) != len(self.people)):
            raise ValueError("people must be a list of different names, in the order of their turns")
        self.start, self.days = _local(data["start"], self.zone), data.get("days", 7)
        if type(self.days) is not int or self.days < 1:
            raise ValueError("days must be a positive whole number")
        self.repeat_s = _positive(data.get("repeat_minutes", 15), "repeat_minutes") * 60
        self.steps = []
        for step in data.get("steps") or [{"minutes": 0, "who": "on_call"}, {"minutes": 5, "who": "second"},
                                          {"minutes": 15, "who": "everyone"}]:
            _keys(step, ("minutes", "who"))
            if step["who"] not in (*ROLES, *self.people):
                raise ValueError(f"who must be a person or one of {', '.join(ROLES)}")
            self.steps.append((60 * (_positive(step["minutes"], "minutes") if step["minutes"] != 0 else 0), step["who"]))
        if self.steps[0][0] != 0 or [at for at, _ in self.steps] != sorted({at for at, _ in self.steps}):
            raise ValueError("steps must start at minute 0 and then get later")
        self.swaps = []
        for swap in data.get("swaps") or ():
            _keys(swap, ("from", "to", "away", "cover"))
            begin, end = _local(swap["from"], self.zone), _local(swap["to"], self.zone)
            if begin >= end or swap["away"] not in self.people or swap["cover"] not in self.people or swap["away"] == swap["cover"]:
                raise ValueError("a swap needs a from before its to, and two different people of the list")
            self.swaps.append((begin, end, swap["away"], swap["cover"]))
        self.hours = None
        if data.get("hours"):
            self.hours = tuple(datetime.strptime(part, "%H:%M").time() for part in str(data["hours"]).split("-"))
            if len(self.hours) != 2 or self.hours[0] >= self.hours[1]:
                raise ValueError('hours must look like "08:00-23:00"')

    def local(self, ts):
        return datetime.fromtimestamp(ts, self.zone).replace(tzinfo=None)

    def turn(self, ts):
        """The people from the one on call to the last in line, with swaps applied. Nobody is in it twice."""
        now = self.local(ts)
        first = (now - self.start) // timedelta(days=self.days)
        order = [self.people[(first + n) % len(self.people)] for n in range(len(self.people))]
        for begin, end, away, cover in self.swaps:
            if begin <= now < end:
                order = [cover if person == away else person for person in order]
        return list(dict.fromkeys(order))

    def who(self, step, ts):
        """The names of one step. After the last step it stays the last step."""
        role, order = self.steps[min(step, len(self.steps) - 1)][1], self.turn(ts)
        if role == "second":
            return order[1:2] or order[:1]
        return {"on_call": order[:1], "everyone": order}.get(role, [role])

    def due(self, step, since):
        """When this step is due for a page of that time. Steps beyond the last one repeat it."""
        last = len(self.steps) - 1
        return since + self.steps[min(step, last)][0] + max(0, step - last) * self.repeat_s

    def awake(self, ts):
        return self.hours is None or self.hours[0] <= self.local(ts).time() < self.hours[1]

    def handover(self, ts):
        """When the next turn begins, as local time."""
        return self.start + ((self.local(ts) - self.start) // timedelta(days=self.days) + 1) * timedelta(days=self.days)


def load(path, reachable):
    try:
        schedule = Schedule(yaml.safe_load(Path(path).read_text(encoding="utf-8")))
    except yaml.YAMLError:
        raise ValueError("the on-call file is not valid YAML") from None
    if missing := sorted(set(schedule.people) - set(reachable)):
        raise ValueError(f"no channel has person: {missing[0]}")
    return schedule


class OnCall:
    """The schedule in force. `reachable`: the people that have a channel."""

    def __init__(self, path, reachable):
        self.path, self.reachable = Path(path), reachable
        self.version, self.schedule, self.broken = version(self.path), load(self.path, reachable), False

    def current(self):
        try:
            found = version(self.path)
            if found != self.version:
                self.version = found
                self.schedule, self.broken = load(self.path, self.reachable), False
        except (OSError, ValueError) as error:
            if not self.broken:
                print(f"notify: the on-call file was not loaded ({error if type(error) is ValueError else type(error).__name__}); "
                      "the previous one stays in force", file=sys.stderr, flush=True)
            self.broken = True
        return self.schedule
