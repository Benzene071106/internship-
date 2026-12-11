"""Nonblocking, best-effort Night Queue publication and heartbeat delivery."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import subprocess
import sys
from time import monotonic
from urllib.parse import urlsplit, urlunsplit

from .publish_results import publish


PUBLISH_INTERVAL = 900
STATUS_PUBLISH_INTERVAL = 60
HEARTBEAT_INTERVAL = 300


def send_heartbeat(url, failed=False):
    try:
        parts = urlsplit(url)
    except ValueError:
        return
    if parts.scheme not in ("https", "http") or not parts.hostname or any(c.isspace() for c in url):
        return
    if failed:
        url = urlunsplit(parts._replace(path=parts.path.rstrip("/") + "/fail"))
    # A heartbeat URL can carry a secret. Send it only on stdin and discard
    # curl's output, even when its configuration or network call fails.
    env = {key: value for key, value in os.environ.items() if key != "OPS_HC_URL"}
    try:
        subprocess.run(["curl", "-q", "-fsS", "-m", "10", "--config", "-"],
                       input="url = " + json.dumps(url) + "\n", text=True, env=env, timeout=12,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        pass


def submit(executor, function, *args, **kwargs):
    try:
        return executor.submit(function, *args, **kwargs)
    except (OSError, RuntimeError):
        if function is publish:
            print("publish failed: background publisher unavailable", file=sys.stderr)


class Notifications:
    def __init__(self, out):
        self.out = out
        self.url = os.environ.get("OPS_HC_URL")
        self.publishing = os.environ.get("OPS_PUBLISH") != "0"
        self.next_publish = monotonic() + PUBLISH_INTERVAL
        self.next_status_publish = monotonic() + STATUS_PUBLISH_INTERVAL
        self.status_publish = None
        self.next_heartbeat = monotonic() + HEARTBEAT_INTERVAL
        self.publisher = ThreadPoolExecutor(max_workers=1) if self.publishing else None
        self.heartbeat = ThreadPoolExecutor(max_workers=1) if self.url else None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self.heartbeat:
            submit(self.heartbeat, send_heartbeat, self.url)
            self.heartbeat.shutdown()
        if self.publisher:
            self.publisher.shutdown()

    def tick(self, current):
        now = monotonic()
        if self.heartbeat and now >= self.next_heartbeat:
            self.next_heartbeat = now + HEARTBEAT_INTERVAL
            submit(self.heartbeat, send_heartbeat, self.url)
        job = current.get("job")
        if self.publisher and job and now >= self.next_publish:
            self.next_publish = now + PUBLISH_INTERVAL
            self.next_status_publish = now + STATUS_PUBLISH_INTERVAL
            submit(self.publisher, publish, self.out, job=job, status="running")
        elif (self.publisher and job and now >= self.next_status_publish
              and (self.status_publish is None or self.status_publish.done())):
            self.next_status_publish = now + STATUS_PUBLISH_INTERVAL
            self.status_publish = submit(self.publisher, publish, self.out,
                                         job=job, status="running", status_only=True)

    def job_finished(self, job, status):
        if self.publisher:
            now = monotonic()
            self.next_publish = now + PUBLISH_INTERVAL
            self.next_status_publish = now + STATUS_PUBLISH_INTERVAL
            submit(self.publisher, publish, self.out, job=job, status=status)
        if self.heartbeat and status == "failed":
            submit(self.heartbeat, send_heartbeat, self.url, failed=True)
