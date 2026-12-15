"""UTC quota accounting from the gateway's reported token usage."""
from collections import Counter
import json
from math import floor

DAY = 86400


def day(ts):
    return floor(ts / DAY)


def tokens(row):
    return sum(row.get(key) or 0 for key in ("prompt_tokens", "output_tokens"))


class Quotas:
    def __init__(self, budgets):
        self.budgets = budgets
        self.used = Counter()
        self.day = None

    def reset(self, ts):
        date = day(ts)
        if self.day is None or date > self.day:
            self.day = date
            self.used.clear()

    def restore(self, path, now):
        self.reset(now)
        if self.budgets and path.is_file():
            with path.open(encoding="utf-8") as stream:
                for line in stream:
                    self.record(json.loads(line), now)

    def retry_after(self, group, now):
        self.reset(now)
        if group in self.budgets and self.used[group] >= self.budgets[group]:
            return max(1, (day(now) + 1) * DAY - floor(now))
        return None

    def record(self, row, now):
        group = row["group"]
        if group in self.budgets:
            self.reset(now)
            if day(row["ts_start"]) == self.day:
                self.used[group] += tokens(row)
