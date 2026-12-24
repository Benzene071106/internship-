"""Fair queueing between tenants in front of vLLM. See docs/fair_queue.md.

vLLM reads prompts in order of arrival, so one tenant's burst makes everyone wait. Here at most `max_pending_tokens`
are at the server without a first token; the rest wait in the Gateway, one line per tenant, and the tenant that has
had the least service for its weight goes next. A request leaves the count at its first token, so running answers do
not hold others back.
"""
import asyncio
from collections import deque
import json
import math

CHARS_PER_TOKEN = 4


def parse_fair_queue(data):
    """(max_pending_tokens, weights), or None when the setting is absent."""
    if data is None:
        return None
    if not isinstance(data, dict) or set(data) - {"max_pending_tokens", "weights"}:
        raise ValueError("fair_queue takes max_pending_tokens and weights")
    limit, weights = data.get("max_pending_tokens"), data.get("weights", {})
    if type(limit) is not int or limit < 1:
        raise ValueError("fair_queue max_pending_tokens must be a positive whole number")
    if not isinstance(weights, dict) or any(not isinstance(k, str) or type(v) not in (int, float)
                                            or not math.isfinite(v) or v <= 0 for k, v in weights.items()):
        raise ValueError("fair_queue weights must map groups to positive numbers")
    return limit, weights


def prompt_tokens(body, chat=False):
    """A rough size of all prompts: exact for token ids, else four characters per token. Only the fields that vLLM reads count."""
    def size(value):
        if isinstance(value, (int, float)):
            return 1  # vLLM also takes true and 5.0 as token ids.
        if isinstance(value, list):
            return sum(map(size, value))
        return len(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)) // CHARS_PER_TOKEN
    return max(1, sum(size(body.get(name) or "") for name in (("messages", "tools", "documents") if chat else ("prompt",))))


class FairQueue:
    """Start-time fair queueing. No awaits inside, so one event loop needs no lock. Also used by the simulation."""

    def __init__(self, limit, weights=()):
        self.limit, self.weights = limit, dict(weights)
        self.pending = 0
        self.clock = 0.0     # start tag of the request sent last
        self.last = {}       # tenant -> finish tag of its newest request
        self.lines = {}      # tenant -> deque of (start tag, cost, item)

    def add(self, tenant, prompt, output, item):
        """The prompt fills the server's reading queue. Prompt and possible output together are the service."""
        start = max(self.clock, self.last.get(tenant, 0.0))
        self.last[tenant] = start + (prompt + output) / self.weights.get(tenant, 1.0)
        self.lines.setdefault(tenant, deque()).append((start, prompt, item))

    def ready(self):
        """Take out everything that may be sent now, in order."""
        out = []
        while self.lines:
            tenant = min(self.lines, key=lambda name: self.lines[name][0][0])
            start, prompt, item = self.lines[tenant][0]
            if self.pending and self.pending + prompt > self.limit:
                break
            self.take(tenant)
            self.clock = start
            self.pending += prompt
            out.append(item)
        if not self.lines and not self.pending:
            self.clock, self.last = 0.0, {}  # idle: old service counts for nothing, and names do not pile up
        return out

    def take(self, tenant):
        self.lines[tenant].popleft()
        if not self.lines[tenant]:
            del self.lines[tenant]

    def discard(self, tenant, item):
        """Take out a request that was not served, and move the tenant's later ones up as if it had never come."""
        line, kept, refund = self.lines.get(tenant, ()), deque(), 0.0
        ends = [entry[0] for entry in line][1:] + [self.last.get(tenant, 0.0)]
        for (start, prompt, waiting), end in zip(line, ends):
            if waiting is item:
                refund = end - start
            else:
                kept.append((start - refund, prompt, waiting))
        if refund:
            self.last[tenant] -= refund
        if kept:
            self.lines[tenant] = kept
        else:
            self.lines.pop(tenant, None)

    def done(self, prompt):
        self.pending -= prompt


class Turnstile:
    """The queue for the Gateway: `await enter(...)` returns a function to call at the first token or at the end."""

    def __init__(self, limit, weights, gauge):
        self.queue, self.gauge = FairQueue(limit, weights), gauge

    def wake(self):
        for future in self.queue.ready():
            future.set_result(None)

    async def enter(self, tenant, prompt, output, timeout):
        future = asyncio.get_running_loop().create_future()
        waiting = self.gauge(tenant)
        waiting.inc()
        self.queue.add(tenant, prompt, output, future)
        self.wake()
        try:
            await asyncio.wait({future}, timeout=timeout)  # unlike wait_for, this never cancels the future itself
            if not future.done():
                raise TimeoutError
        except BaseException:
            if future.done():
                self.queue.done(prompt)  # it was sent on in the same moment
            else:
                self.queue.discard(tenant, future)
            self.wake()
            raise
        finally:
            waiting.dec()
        left = False

        def leave():
            nonlocal left
            if not left:
                left = True
                self.queue.done(prompt)
                self.wake()
        return leave
