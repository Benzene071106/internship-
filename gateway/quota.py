"""UTC quota accounting from the gateway's reported token usage."""
from collections import Counter
import json
import logging
from math import floor

DAY = 86400


def day(ts):
    return floor(ts / DAY)


def load_rows(path, *, require_ts=True):
    """Read a gateway JSONL log. Return (rows, bad) where bad lists 1-based numbers of unreadable lines:
    not JSON, not an object, without a string group, or (if require_ts) without a numeric ts_start."""
    rows, bad = [], []
    with path.open(encoding="utf-8", errors="replace") as stream:
        for number, line in enumerate(stream, 1):
            try:
                row = json.loads(line)
                if not isinstance(row, dict) or not isinstance(row.get("group"), str):
                    raise ValueError
                if require_ts:
                    float(row["ts_start"])
            except (ValueError, TypeError, KeyError):
                bad.append(number)
                continue
            rows.append(row)
    return rows, bad


def tokens(row):
    return sum(row.get(key) or 0 for key in ("prompt_tokens", "output_tokens"))


class Quotas:
    def __init__(self, budgets):
        self.budgets = budgets
        self.used = Counter()
        self.reserved = Counter()
        self.day = None

    def reset(self, ts):
        date = day(ts)
        if self.day is None or date > self.day:
            self.day = date
            self.used.clear()

    def restore(self, path, now, *, authenticated_only=False):
        self.reset(now)
        if self.budgets and path.is_file():
            rows, bad = load_rows(path)
            for row in rows:
                if not authenticated_only or row.get("authenticated") is True:
                    self.record(row, now)
            if bad:
                # A crash mid-write can leave a partial last line (stress finding GW-ST-05).
                logging.getLogger(__name__).warning("Skipped %d unreadable gateway log lines", len(bad))

    def retry_after(self, group, now):
        self.reset(now)
        if group in self.budgets and self.used[group] + self.reserved[group] >= self.budgets[group]:
            return max(1, (day(now) + 1) * DAY - floor(now))
        return None

    def limits(self, group):
        return group in self.budgets

    def reserve(self, group, amount):
        """Hold a request's estimated prompt and output cap while it runs, so concurrent requests cannot all pass the
        budget check before any of them is counted (stress finding GW-ST-06)."""
        if group not in self.budgets:
            return 0
        self.reserved[group] += amount
        return amount

    def release(self, group, amount):
        if amount:
            self.reserved[group] -= amount

    def record(self, row, now):
        group = row["group"]
        if group in self.budgets:
            self.reset(now)
            if day(row["ts_start"]) == self.day:
                self.used[group] += tokens(row)
