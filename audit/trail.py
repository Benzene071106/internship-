"""Audit events for a service: throttled rejections, retried reload records and drop counters."""
from asyncio import Lock, to_thread
from collections import deque
from ipaddress import ip_address
import logging
import os
from time import monotonic

from prometheus_client import Counter

from .log import AuditFull, append


MAX_DETAIL = 200
USED_S = 3600  # A key in use is recorded once an hour, unless OPS_AUDIT_EVERY=1. Every single request is in the request log.


def where(request):
    """The caller's address and the route's own name, never the path that the client typed."""
    source = request.remote
    if os.environ.get("OPS_TRUST_PROXY") == "1":  # Only behind a proxy that overwrites this header.
        try:
            source = str(ip_address(request.headers.get("X-Real-IP", "")))
        except ValueError:
            pass
    resource = request.match_info.route.resource
    return {"source": source, "route": resource.canonical if resource else None}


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
        self.last_rejection, self.last_use = {}, {}
        self.pending_reloads = deque()
        self.lock = Lock()
        self.rotation_failed = self.every = False

    def configure(self):
        """Read OPS_AUDIT_LOG and its limits. Without a path, no events are recorded."""
        self.path = os.environ.get("OPS_AUDIT_LOG")
        self.every = os.environ.get("OPS_AUDIT_EVERY") == "1"  # Every accepted and refused request, at one disk write each.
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

    async def write(self, actor, action, outcome, details):
        try:
            await to_thread(append, self.path, actor=actor, action=action, target=self.service, outcome=outcome, **details,
                            max_bytes=self.max_bytes, keep=self.keep, on_rotation=self.report_rotation)
            return True
        except AuditFull:
            return False
        except (OSError, ValueError):
            self.log.error("%s authentication audit write failed", self.service.capitalize())
            return False

    async def record(self, actor, action, outcome, **details):
        if not self.path:
            return
        details = {name: str(value)[:MAX_DETAIL] for name, value in details.items() if value}
        if action == "auth_rejected" and not self.every:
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
                if not await self.write("service", "key_reload", self.pending_reloads[0], {}):
                    break
                self.pending_reloads.popleft()
            if action != "key_reload" and not await self.write(actor, action, outcome, details):
                self.dropped.inc()

    async def used(self, actor, key_id, request):
        """Record who is using which key, once an hour or at every request."""
        slot, now = (actor, key_id), monotonic()
        if self.path and self.every:
            await self.record(actor, "key_used", "ok", key_id=key_id, **where(request))
        elif self.path and now - self.last_use.get(slot, now - USED_S) >= USED_S:
            self.last_use = {known: seen for known, seen in self.last_use.items() if now - seen < USED_S}
            self.last_use[slot] = now
            await self.record(actor, "key_used", "ok", key_id=key_id, **where(request))

    async def key_changes(self, before, after):
        """Record what a reload changed. Both map an ID to (label, value); a value may have `revoked`."""
        for key in dict.fromkeys((*before, *after)):
            (label, old), (new_label, new) = before.get(key, (None, None)), after.get(key, (None, None))
            if old != new:
                action = ("key_added" if old is None else "key_removed" if new is None
                          else "key_revoked" if getattr(new, "revoked", False) and not old.revoked else "key_changed")
                await self.record("service", action, "ok", key_id=new_label or label)

    def keep_actors(self, actors):
        self.last_rejection = {slot: seen for slot, seen in self.last_rejection.items() if slot[1] in actors}
