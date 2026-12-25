"""The Gateway's request log: one JSON line for each request, and optionally one file for each UTC day."""
from datetime import datetime, timedelta, timezone
import json
import logging
import re

from prometheus_client import Counter


def utc_date(ts):
    return datetime.fromtimestamp(ts, timezone.utc).date()


class RequestLog:
    """A full disk must not stop inference, so a failed write is counted and never raised."""

    def __init__(self, path, keep_days, registry):
        self.path, self.keep_days = path, keep_days
        self.file, self.day, self.torn, self.failing = None, None, False, False
        self.seq = 0  # Counts lost rows too, so that a reader of the file sees the hole. Starts again with the process.
        self.failures = Counter("gateway_request_log_failures_total", "Request log rows or files that could not be written",
                                registry=registry)

    def failed(self, action, error):
        self.failures.inc()
        if not self.failing:  # Once, not for every request while the disk is full.
            logging.getLogger(__name__).error("Request log %s failed: %s", action, type(error).__name__)
        self.failing = True

    def open(self, now):
        """Open the file for today. Raise if that is impossible, so that a wrong path shows at start-up."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.day = utc_date(now)
        if self.keep_days and self.path.is_file() and (written := utc_date(self.path.stat().st_mtime)) < self.day:
            self.rotate(written)
        self.file = self.path.open("ab", buffering=0)

    def rotate(self, day):
        """Move the file of a finished day aside and delete the days that are too old."""
        try:
            target = self.path.with_name(f"{self.path.stem}-{day}{self.path.suffix}")
            if target.exists():
                raise FileExistsError(target)
            self.path.replace(target)
            oldest = self.day - timedelta(days=self.keep_days)
            name = re.compile(re.escape(self.path.stem) + r"-(\d{4}-\d\d-\d\d)" + re.escape(self.path.suffix))
            for file in self.path.parent.iterdir():
                if (match := name.fullmatch(file.name)) and match[1] < oldest.isoformat():
                    file.unlink()
        except OSError as error:
            self.failed("rotation", error)

    def write(self, record, now):
        self.seq += 1
        try:
            if self.keep_days and utc_date(now) > self.day:
                finished, self.day = self.day, utc_date(now)
                self.file.close()  # Windows cannot rename an open file.
                self.rotate(finished)
                self.file = self.path.open("ab", buffering=0)
            elif self.file.closed:  # Opening it failed earlier.
                self.file = self.path.open("ab", buffering=0)
            data = b"\n" * self.torn + json.dumps({**record, "seq": self.seq}).encode() + b"\n"
            written = self.file.write(data)
            self.torn = written != len(data)  # The next row then starts on a new line.
            if self.torn:
                raise OSError("partial write")
            self.failing = False
        except OSError as error:
            self.failed("write", error)

    def close(self):
        self.file.close()
