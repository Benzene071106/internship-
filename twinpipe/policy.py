"""Policy rules and the admission gate.

The *same* ``PolicyGate`` class is used by the simulator (to predict) and by the
replay client (to enforce for real). That keeps prediction and measurement
comparable: only the server model differs, never the policy logic.

Gate semantics
--------------
* Every request arrives at the gateway queue.
* Waiting requests are considered highest priority first, oldest first.
* A request is admitted if its rule's ``max_inflight`` and the global cap allow.
  A request blocked by its own rule's cap does not block other rules.
* Rules apply only inside their time windows (wall clock = traffic start clock + ts).
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable, Optional, Protocol

import yaml

from .contracts import Policy, Rule, TrafficRequest

NO_RULE = -1


def load_policy(path: Path) -> Policy:
    return Policy.model_validate(yaml.safe_load(Path(path).read_text()))


def baseline_policy() -> Policy:
    return Policy(name="baseline", description="No caps, no priorities: what happens today.")


def _clock_to_s(hhmm: str) -> int:
    h, m = hhmm.strip().split(":")
    return int(h) * 3600 + int(m) * 60


def _in_window(window: str, clock_s: float) -> bool:
    start, end = (_clock_to_s(x) for x in window.split("-"))
    t = clock_s % 86400
    return start <= t < end if start <= end else (t >= start or t < end)  # overnight windows


class _Waiting(Protocol):
    req: TrafficRequest
    arrival_t: float


class PolicyGate:
    def __init__(self, policy: Policy, start_clock: str = "00:00"):
        self.policy = policy
        self.start_s = _clock_to_s(start_clock)

    def rule_index(self, req: TrafficRequest, t: float) -> int:
        clock = self.start_s + t
        for i, rule in enumerate(self.policy.rules):
            if not _matches(rule, req):
                continue
            if rule.windows and not any(_in_window(w, clock) for w in rule.windows):
                continue
            return i
        return NO_RULE

    def priority(self, rule_idx: int) -> int:
        return self.policy.default_priority if rule_idx == NO_RULE else self.policy.rules[rule_idx].priority

    def cap(self, rule_idx: int) -> Optional[int]:
        return None if rule_idx == NO_RULE else self.policy.rules[rule_idx].max_inflight

    def select(self, waiting: Iterable[_Waiting], t: float,
               inflight_by_rule: dict[int, int], total_inflight: int) -> list[tuple[_Waiting, int]]:
        """Return (item, rule_idx) pairs to admit now. Does not mutate the inputs."""
        counts = dict(inflight_by_rule)
        total = total_inflight
        gcap = self.policy.global_max_inflight
        tagged = [(w, self.rule_index(w.req, t)) for w in waiting]
        tagged.sort(key=lambda x: (-self.priority(x[1]), x[0].arrival_t))
        chosen: list[tuple[_Waiting, int]] = []
        for w, ri in tagged:
            if gcap is not None and total >= gcap:
                break
            cap = self.cap(ri)
            if cap is not None and counts.get(ri, 0) >= cap:
                continue
            chosen.append((w, ri))
            counts[ri] = counts.get(ri, 0) + 1
            total += 1
        return chosen


def _matches(rule: Rule, req: TrafficRequest) -> bool:
    m = rule.match
    return (m.tenant is None or m.tenant == req.tenant) and (m.workload is None or m.workload == req.workload)
