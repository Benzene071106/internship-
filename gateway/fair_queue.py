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
SHARE = 7  # With `slots`, a team may hold up to this many times what is still free: 7/8 alone, 7/15 each if two are greedy.


def parse_fair_queue(data):
    """(max_pending_tokens, weights), with slots as a third value if given, or None when the setting is absent."""
    if data is None:
        return None
    if not isinstance(data, dict) or set(data) - {"max_pending_tokens", "weights", "slots"}:
        raise ValueError("fair_queue takes max_pending_tokens, weights and slots")
    limit, weights = data.get("max_pending_tokens"), data.get("weights", {})
    if type(limit) is not int or limit < 1:
        raise ValueError("fair_queue max_pending_tokens must be a positive whole number")
    if not isinstance(weights, dict) or any(not isinstance(k, str) or type(v) not in (int, float)
                                            or not math.isfinite(v) or v <= 0 for k, v in weights.items()):
        raise ValueError("fair_queue weights must map groups to positive numbers")
    if "slots" not in data:
        return limit, weights
    if type(data["slots"]) is not int or data["slots"] <= SHARE:
        raise ValueError(f"fair_queue slots must be a whole number above {SHARE}: the server's max_num_seqs")
    return limit, weights, data["slots"]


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

    def add(self, tenant, prompt, output, item, parallel=1):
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

    def finish(self, tenant, parallel=1):
        """An answer has ended. Only SlotQueue counts them."""


class SlotQueue(FairQueue):
    """The same queue, which also keeps some of the server's request slots free. FairQueue forgets a request at its first token,
    so one team's long answers can fill every slot, and then a chat waits until one of them ends."""

    def __init__(self, limit, weights, slots):
        super().__init__(limit, weights)
        self.slots, self.running, self.size = slots, {}, {}  # {tenant: completions at the server}, {waiting item: completions}

    def add(self, tenant, prompt, output, item, parallel=1):
        super().add(tenant, prompt, output, item)
        self.size[item] = parallel

    def fits(self, tenant):
        """A team without anything at the server always may: otherwise a request larger than its share would wait for ever."""
        own, more = self.running.get(tenant, 0), self.size[self.lines[tenant][0][2]]
        return not own or own + more <= SHARE * (self.slots - sum(self.running.values()) - more)

    def ready(self):
        out = []
        while allowed := [tenant for tenant in self.lines if self.fits(tenant)]:
            tenant = min(allowed, key=lambda name: self.lines[name][0][0])
            start, prompt, item = self.lines[tenant][0]
            if self.pending and self.pending + prompt > self.limit:
                break
            self.take(tenant)
            self.running[tenant] = self.running.get(tenant, 0) + self.size.pop(item)
            self.clock = max(self.clock, start)  # a team that had to wait for a slot comes with an old tag
            self.pending += prompt
            out.append(item)
        if not self.lines and not self.pending:
            self.clock, self.last = 0.0, {}
        return out

    def discard(self, tenant, item):
        super().discard(tenant, item)
        self.size.pop(item, None)

    def finish(self, tenant, parallel=1):
        self.running[tenant] -= parallel
        if not self.running[tenant]:
            del self.running[tenant]


def make_queue(limit, weights, slots=None):
    return SlotQueue(limit, weights, slots) if slots else FairQueue(limit, weights)


class Turnstile:
    """The queue for the Gateway: `await enter(...)` returns a function to call at the first token, and at the end
    with ended=True. Only a queue with slots tells the two apart."""

    def __init__(self, limit, weights, gauge, slots=None):
        self.queue, self.gauge = make_queue(limit, weights, slots), gauge

    def wake(self):
        for future in self.queue.ready():
            future.set_result(None)

    async def enter(self, tenant, prompt, output, timeout, parallel=1):
        future = asyncio.get_running_loop().create_future()
        waiting = self.gauge(tenant)
        waiting.inc()
        self.queue.add(tenant, prompt, output, future, parallel)
        self.wake()
        try:
            await asyncio.wait({future}, timeout=timeout)  # unlike wait_for, this never cancels the future itself
            if not future.done():
                raise TimeoutError
        except BaseException:
            if future.done():
                self.queue.done(prompt)  # it was sent on in the same moment
                self.queue.finish(tenant, parallel)
            else:
                self.queue.discard(tenant, future)
            self.wake()
            raise
        finally:
            waiting.dec()
        left = over = False

        def leave(ended=False):
            nonlocal left, over
            if not left:
                left = True
                self.queue.done(prompt)
                self.wake()
            if ended and not over:
                over = True
                self.queue.finish(tenant, parallel)
                self.wake()
        return leave
