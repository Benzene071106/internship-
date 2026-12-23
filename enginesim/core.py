"""Simulate one vLLM server step by step, the way its V1 scheduler works.

Every step first gives each running request one token, then spends what is left of the token budget on prompts, in
order of arrival. A prompt that does not fit is read in chunks. The KV cache is counted in blocks; when it is full, the
request admitted last loses its blocks and starts over. Only the time one step takes is fitted (`Engine`). Queueing,
waves and overload follow from the scheduling. A request that starts over still finds those of its blocks in the prefix
cache that nobody has overwritten yet, oldest first, so it repeats only part of the work.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import heapq
import math
from typing import Callable, Iterable


@dataclass(frozen=True)
class Engine:
    """Server settings and the seconds one step costs. Defaults: Qwen3-32B-FP8, vLLM 0.11.1, one B200."""
    kv_tokens: int = 443_536
    max_num_seqs: int = 2048
    batch_tokens: int = 8192
    block: int = 16
    step_s: float = 0.0192  # a step that reads prompts
    token_s: float = 45.3e-6  # ... per token in the step
    unaligned_token_s: float = 98.5e-6  # ... extra per token above graph_tokens when the total is not a multiple of 4
    decode_s: float = 10e-6  # ... per request that is generating next to it
    decode_context_s: float = 0.66e-6  # ... per token of context those requests hold
    slow_tokens: int = 6600  # above this many tokens the unaligned extra is larger ...
    slow_token_s: float = 190e-6  # ... this much per token
    generate_s: float = 0.0125  # a step that only generates
    generate_request_s: float = 64e-6  # ... per request
    context_s: float = 44e-9  # per token of context those requests hold
    graph_tokens: int = 512  # smaller steps are padded to a compiled size
    ingest_s: float = 1.0e-3  # the server takes in one request at a time, each this long ...
    ingest_token_s: float = 0.56e-6  # ... plus this per prompt token

    def step_time(self, prompt: int, generating: int, context: int) -> float:
        tokens = prompt + generating
        if prompt:
            seconds = self.step_s + tokens * self.token_s + generating * self.decode_s + context * self.decode_context_s
        else:
            seconds = self.generate_s + generating * self.generate_request_s + context * self.context_s
        if tokens > self.graph_tokens and tokens % 4:
            seconds += tokens * (self.slow_token_s if tokens > self.slow_tokens else self.unaligned_token_s)
        return seconds


@dataclass(frozen=True)
class Request:
    arrival: float
    prompt: int
    output: int
    tenant: str = ""
    cached: int = 0  # leading prompt tokens already in the prefix cache; they cost no compute


@dataclass(slots=True)
class Result:
    request: Request
    first_token: float = math.nan
    finish: float = math.nan
    admitted: float = math.nan
    preemptions: int = 0

    @property
    def ttft(self) -> float:
        return self.first_token - self.request.arrival

    @property
    def e2e(self) -> float:
        return self.finish - self.request.arrival

    @property
    def itl(self) -> float:
        return (self.finish - self.first_token) / (self.request.output - 1) if self.request.output > 1 else math.nan


@dataclass(slots=True, eq=False)
class _Live:
    result: Result
    need: int          # tokens to read before the next token comes out (prompt, plus output so far after a preemption)
    out: int = 0  # tokens generated up to `tick`
    read: int = 0
    blocks: int = 0  # blocks held while reading; while generating they follow from the tick
    tick: int = -1  # step count when it began generating, -1 while it is reading
    epoch: int = 0
    kept: int = 0  # full blocks left in the prefix cache by a preemption ...
    mark: int = 0  # ... which are overwritten once `allocated` passes this count


@dataclass
class Trace:
    """Optional record of each step: (start, seconds, prompt tokens, generating, running, waiting, KV blocks used)."""
    steps: list = field(default_factory=list)


def simulate(requests: Iterable[Request], engine: Engine = Engine(), *,
             on_finish: Callable[[Result], Request | None] | None = None, until: float = math.inf,
             trace: Trace | None = None) -> list[Result]:
    """Run until every request is done. `on_finish` may return the next request of the same client (a closed loop)."""
    block, total = engine.block, engine.kv_tokens // engine.block
    arrivals: list[tuple[float, int, Request]] = []
    serial = 0

    def offer(request: Request) -> None:
        nonlocal serial
        if request.prompt < 1 or request.output < 1:
            raise ValueError("a request needs at least one prompt token and one output token")
        if -(-(request.prompt + request.output) // block) > total:
            raise ValueError("a request larger than the whole KV cache can never finish")
        heapq.heappush(arrivals, (request.arrival, serial, request))
        serial += 1

    for request in requests:
        offer(request)

    results: list[Result] = []
    waiting: deque[_Live] = deque()
    running: dict[_Live, None] = {}     # in order of admission
    reading: dict[_Live, None] = {}     # the part of `running` whose prompt is not finished
    finishing: dict[int, list[tuple[_Live, int]]] = {}  # tick -> requests that produce their last token then
    grows = [0] * block                 # generating requests by the tick (mod block) at which they need a new block
    free, generating, context, tick = total, 0, 0, 0
    allocated = 0                       # new blocks handed out so far
    now = ready = 0.0                   # `ready`: when the server finished taking in the previous request

    def held(live: _Live) -> int:
        if live.tick < 0:
            return live.blocks
        return -(-(live.need + tick - live.tick) // block)

    def drop(live: _Live) -> None:
        """Take a request off the GPU."""
        nonlocal free, generating, context
        free += held(live)
        del running[live]
        if live.tick < 0:
            del reading[live]
        else:
            generating -= 1
            context -= live.need + tick - live.tick
            grows[(live.tick - live.need) % block] -= 1

    def preempt() -> None:
        """The request admitted last loses its blocks and goes back to the head of the queue."""
        victim = next(reversed(running))
        victim.mark = allocated + free
        victim.kept = (victim.read if victim.tick < 0 else victim.need + tick - victim.tick) // block
        drop(victim)
        if victim.tick >= 0:
            victim.out += tick - victim.tick
            victim.need = victim.result.request.prompt + victim.out
            victim.tick, victim.epoch = -1, victim.epoch + 1
        victim.read = victim.blocks = 0
        victim.result.preemptions += 1
        waiting.appendleft(victim)

    def take_in() -> None:
        nonlocal ready
        while arrivals:
            arrival, _, request = arrivals[0]
            done = max(arrival, ready) + engine.ingest_s + engine.ingest_token_s * request.prompt
            if done > now:
                return
            heapq.heappop(arrivals)
            ready = done
            live = _Live(Result(request), request.prompt)
            live.read = min(request.cached // block * block, request.prompt - 1)
            results.append(live.result)
            waiting.append(live)

    while now < until:
        take_in()
        if not running and not waiting:
            if not arrivals:
                break
            arrival, _, request = arrivals[0]
            now = max(arrival, ready) + engine.ingest_s + engine.ingest_token_s * request.prompt
            continue

        # Running requests go first: each generating request computes one token and its context grows by one.
        preempted = False
        while grows[tick % block] > free:
            preempt()
            preempted = True
        free -= grows[tick % block]
        allocated += grows[tick % block]
        budget = engine.batch_tokens - generating
        read = 0
        done_reading: list[_Live] = []

        def chunk(live: _Live) -> bool:
            nonlocal free, allocated, budget, read
            hits = 0
            if live.kept and not live.blocks:
                hits = min(live.kept - max(0, allocated - live.mark), (live.need - 1) // block)
                hits = max(0, hits)
            start = max(live.read, hits * block)
            size = min(live.need - start, budget)
            more = -(-(start + size) // block) - live.blocks
            if more > free:
                return False
            free -= more
            allocated += more - hits
            live.blocks += more
            live.read = start + size
            live.kept = 0
            budget -= size
            read += size
            if live.read == live.need:
                done_reading.append(live)
            return True

        for live in list(reading):
            if budget <= 0:
                break
            while live in running and not chunk(live):
                preempt()
                preempted = True
        while waiting and not preempted and budget > 0 and len(running) < engine.max_num_seqs:
            live = waiting[0]
            if not chunk(live):
                break
            waiting.popleft()
            running[live] = reading[live] = None
            if math.isnan(live.result.admitted):
                live.result.admitted = now
        if not read and not generating:
            continue  # everything was preempted: the next pass starts with an empty cache

        seconds = engine.step_time(read, generating, context)
        if trace is not None:
            trace.steps.append((now, seconds, read, generating, len(running), len(waiting), total - free))
        now += seconds
        tick += 1
        context += generating

        for live, epoch in finishing.pop(tick, ()):
            if live.epoch == epoch and live.tick >= 0:
                drop(live)
                live.result.finish = now
                if on_finish and (following := on_finish(live.result)):
                    offer(following)
        for live in done_reading:
            del reading[live]
            result = live.result
            live.out += 1
            if math.isnan(result.first_token):
                result.first_token = now
            left = result.request.output - live.out
            if left == 0:
                free += live.blocks
                del running[live]
                result.finish = now
                if on_finish and (following := on_finish(result)):
                    offer(following)
                continue
            live.tick = tick
            generating += 1
            context += live.need
            grows[(tick - live.need) % block] += 1
            finishing.setdefault(tick + left, []).append((live, live.epoch))
    return results


def closed_loop(clients: Iterable[tuple[int, int, int] | tuple[int, int, int, str]], engine: Engine = Engine(), *,
                duration: float = 240.0, turnaround_s: float = 0.0, start: float = 0.0,
                trace: Trace | None = None) -> list[Result]:
    """`clients`: (how many, prompt, output[, tenant]). Each sends its next request when the last one is done, until
    `duration`. All start together on an empty server, as in `b200/loadtest.py`."""
    first = [Request(start, prompt, output, *tenant) for count, prompt, output, *tenant in clients for _ in range(count)]

    def again(result: Result) -> Request | None:
        when = result.finish + turnaround_s
        old = result.request
        return Request(when, old.prompt, old.output, old.tenant) if when < start + duration else None

    return simulate(first, engine, on_finish=again, trace=trace)


def measured_window(results: Iterable[Result], start: float, end: float) -> list[Result]:
    """The requests that `b200/loadtest.py` would count: started inside the window and finished at any time."""
    return [r for r in results if start <= r.request.arrival < end and not math.isnan(r.finish)]


def quantile(values: Iterable[float], q: float) -> float:
    """Nearest rank, as in `b200/loadtest.py`."""
    ordered = sorted(values)
    return ordered[math.ceil(q * len(ordered)) - 1] if ordered else math.nan
