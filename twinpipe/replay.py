"""Replay recorded traffic against a live server, enforcing a policy for real.

Used to *measure* what a policy does, so the simulator's prediction can be
checked. Replay always runs in real time: compressing time would change the
server's behaviour and make the comparison meaningless.

Run it on the real server only inside an approved window (e.g. the idle night
slot), because it sends real load.
"""
from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass
from typing import Callable, Optional

from .client import auth_headers, make_client, make_prompt, resolve_model, stream_completion
from .contracts import Policy, RequestOutcome, TrafficMeta, TrafficRequest
from .policy import PolicyGate


@dataclass
class _W:
    req: TrafficRequest
    arrival_t: float


async def replay(
    base_url: str,
    meta: TrafficMeta,
    reqs: list[TrafficRequest],
    policy: Policy,
    model: Optional[str] = None,
    api_key: Optional[str] = None,
    timeout_s: float = 600.0,
    seed: int = 3,
    log: Callable[[str], None] = print,
) -> list[RequestOutcome]:
    gate = PolicyGate(policy, meta.start_clock)
    headers = auth_headers(api_key)
    rng = random.Random(seed)
    prompts = {r.req_id: make_prompt(r.prompt_tokens, rng) for r in reqs}

    waiting: list[_W] = []
    inflight_by_rule: dict[int, int] = {}
    inflight_total = 0
    outcomes: dict[str, RequestOutcome] = {}
    wake = asyncio.Event()
    tasks: set[asyncio.Task] = set()
    all_arrived = asyncio.Event()

    async with make_client(timeout_s) as client:
        model_id = await resolve_model(client, base_url, model, headers)
        t0 = time.perf_counter()

        def now() -> float:
            return time.perf_counter() - t0

        async def arrivals() -> None:
            for r in reqs:
                delay = r.ts - now()
                if delay > 0:
                    await asyncio.sleep(delay)
                waiting.append(_W(r, r.ts))
                wake.set()
            all_arrived.set()
            wake.set()

        async def run_one(w: _W, rule_idx: int, admit_t: float) -> None:
            nonlocal inflight_total
            r = w.req
            try:
                s = await stream_completion(client, base_url, model_id, prompts[r.req_id],
                                            r.max_tokens, headers)
                outcomes[r.req_id] = RequestOutcome(
                    req_id=r.req_id, tenant=r.tenant, workload=r.workload, arrival_t=r.ts,
                    admit_t=admit_t,
                    first_token_t=admit_t + s.ttft_s if s.ok and s.ttft_s is not None else None,
                    done_t=admit_t + s.e2e_s if s.ok and s.e2e_s is not None else None,
                    ok=s.ok,
                )
            finally:
                inflight_by_rule[rule_idx] -= 1
                inflight_total -= 1
                wake.set()

        arr_task = asyncio.create_task(arrivals())
        last_log = 0.0
        while not (all_arrived.is_set() and not waiting and inflight_total == 0):
            try:
                await asyncio.wait_for(wake.wait(), timeout=0.05)  # also re-checks time windows
            except asyncio.TimeoutError:
                pass
            wake.clear()
            if waiting:
                t = now()
                chosen = gate.select(waiting, t, inflight_by_rule, inflight_total)
                if chosen:
                    ids = {id(w) for w, _ in chosen}
                    waiting[:] = [w for w in waiting if id(w) not in ids]
                    for w, ri in chosen:
                        inflight_by_rule[ri] = inflight_by_rule.get(ri, 0) + 1
                        inflight_total += 1
                        task = asyncio.create_task(run_one(w, ri, t))
                        tasks.add(task)
                        task.add_done_callback(tasks.discard)
            if now() - last_log > 10:
                last_log = now()
                log(f"  t={now():6.1f}s  waiting={len(waiting):<5} in flight={inflight_total:<4} "
                    f"done={len(outcomes)}/{len(reqs)}")
        await arr_task

    return [outcomes.get(r.req_id) or RequestOutcome(
        req_id=r.req_id, tenant=r.tenant, workload=r.workload, arrival_t=r.ts, admit_t=r.ts,
        first_token_t=None, done_t=None, ok=False) for r in reqs]
