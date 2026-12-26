"""The second worst case: the same disasters as stress.worst_case with new traffic, judged with F3 v7 and F4 v6.

    python -m stress.worst_second --attack --out DIR
    python -m stress.worst_second --score DIR       # once

Plan and pass marks: docs/evidence/worst_second_prereg.md. It changes only what stands here; the rest is stress.worst_case.
"""
import asyncio
import random

from forecast import core
from forecast.v5 import OnTime
from scripts import f3_clients_dgx
from stress import worst_case as worst
from twinloop import f3_crowds

PAUSE_S = 5.0  # The clients of the creeping flood read about this long before they ask again. That is what F3 v6 and v7 are for.
TRAFFIC = {"CHAT": (768, 96), "CREEP": ((640, 512), 1.35), "SUDDEN": ((2048, 128), 0.7),
           "CULPRITS": {"creeping-overload": "imports", "sudden-flood": "reports"}}
FIRST_LANE, FIRST_JUDGE = worst.WorstLane, worst.judge


class Lane(FIRST_LANE):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.seed = 2  # New arrival times for the ordinary teams.

    async def request(self, tenant, seconds=0, wait=30.0, shape=None, **extra):
        return await super().request(tenant, seconds, wait, shape or worst.CHAT, **extra)

    async def flooder(self, tenant, shape, delay):
        if tenant != worst.CULPRITS["creeping-overload"]:
            return await super().flooder(tenant, shape, delay)
        dice = random.Random(f"{tenant} {delay}")
        await asyncio.sleep(delay)
        while True:
            answered = await self.request(tenant, wait=600, shape=shape) == 200
            await asyncio.sleep(dice.expovariate(1 / PAUSE_S) if answered else worst.RETRY_S)


def f4(kv, marks, rule, slow_after):
    start, stop = (marks[name]["start"] for name in ("creeping-overload", "hang-in-overload"))
    watcher = rule()
    warned = [t for t, value in kv if (seen := watcher.observe(t, value)) and seen["warning"]]
    first = next((t - start for t in warned if start <= t < stop), None)
    false = sum(t < start for t in warned)
    return {"false_alarms_while_quiet": false, "warned_after_s": first, "slow_after_s": slow_after,
            "ok": not false and first is not None and slow_after is not None and first < slow_after}


def judge(result, rows, pages, kv, attack=None):
    """The marks of the first worst case, but F3 v7 and F4 v6 count. The versions that count there are reported beside them."""
    found = FIRST_JUDGE(result, rows, pages, kv, attack)
    parts, slow_after = found["parts"], found["F4"]["slow_after_s"]
    found["F3 v4"], found["F3"] = {"ok": parts["F3"], **found["F3"]}, f3_clients_dgx.worst(result, rows, f3_crowds.explain)
    found["F3 v6"] = f3_clients_dgx.worst(result, rows)
    found["F4 v3"], found["F4"] = (f4(kv, result["marks"], rule, slow_after) for rule in (core.Watcher, OnTime))
    parts["F3"], parts["F4"] = found["F3"]["verdict"] == "PASS", found["F4"]["ok"]
    if found["verdict"] != "NOT SCORED":
        found["verdict"] = "PASS" if all(parts.values()) else "FAIL"
    return found


SETTINGS = {**TRAFFIC, "WorstLane": Lane, "judge": judge}


def main(argv=None):
    for name, value in SETTINGS.items():
        setattr(worst, name, value)
    return worst.main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
