"""Audit events for a service: throttled rejections, retried reload records and drop counters."""
from asyncio import Lock, to_thread
from collections import deque
import logging
import os
from time import monotonic

from prometheus_client import Counter

from .log import AuditFull, append


class AuditTrail:
    def __init__(self, service, reasons, registry):
        self.service, self.path = service, None
        self.log = logging.getLogger(__name__)
        self.suppressed = Counter(f"{service}_audit_suppressed_total", f"Throttled {service} audit records",
                                  ("reason",), registry=registry)
        self.dropped = Counter(f"{service}_audit_dropped_total", f"{service.capitalize()} audit records that could not be written",
                               registry=registry)
        self.rotations = Counter(f"{service}_audit_rotations_total", f"Completed {service} audit rotations", registry=registry)
        self.rotation_failures = Counter(f"{service}_audit_rotation_failures_total", f"Failed {service} audit rotations",
                                         registry=registry)
        for reason in reasons:
            self.suppressed.labels(reason)
        self.last_rejection = {}
        self.pending_reloads = deque()
        self.lock = Lock()
        self.rotation_failed = False

    def configure(self):
        """Read OPS_AUDIT_LOG and its limits. Without a path, no events are recorded."""
        self.path = os.environ.get("OPS_AUDIT_LOG")
        limits = []
        for setting, default in (("OPS_AUDIT_MAX_BYTES", 64 * 1024 * 1024), ("OPS_AUDIT_KEEP", 5)):
            try:
                value = int(os.environ.get(setting, default))
                if value <= 0:
                    raise ValueError
            except ValueError:
                raise ValueError(f"{setting} must be a positive integer") from None
            limits.append(value)
        self.max_bytes, self.keep = limits

    def report_rotation(self, success):
        if success:
            self.rotations.inc()
            self.rotation_failed = False
        else:
            self.rotation_failures.inc()
            if not self.rotation_failed:
                self.log.error("%s audit rotation failed", self.service.capitalize())
                self.rotation_failed = True

    async def write(self, actor, action, outcome):
        try:
            await to_thread(append, self.path, actor=actor, action=action, target=self.service, outcome=outcome,
                            max_bytes=self.max_bytes, keep=self.keep, on_rotation=self.report_rotation)
            return True
        except AuditFull:
            return False
        except (OSError, ValueError):
            self.log.error("%s authentication audit write failed", self.service.capitalize())
            return False

    async def record(self, actor, action, outcome):
        if not self.path:
            return
        if action == "auth_rejected":
            slot = outcome, actor
            now = monotonic()
            previous = self.last_rejection.get(slot)
            if previous is not None and now - previous < 1:
                self.suppressed.labels(outcome).inc()
                return
            self.last_rejection[slot] = now
        async with self.lock:
            if action == "key_reload":
                self.pending_reloads.append(outcome)
            # If even the active file was unwritable, retry pending reloads before new records.
            while self.pending_reloads:
                if not await self.write("service", "key_reload", self.pending_reloads[0]):
                    break
                self.pending_reloads.popleft()
            if action != "key_reload" and not await self.write(actor, action, outcome):
                self.dropped.inc()

    def keep_actors(self, actors):
        self.last_rejection = {slot: seen for slot, seen in self.last_rejection.items() if slot[1] in actors}
