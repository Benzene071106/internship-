"""A log reader for F3 that also sees the requests whose clients gave up (docs/evidence/f3_gave_up_prereg.md).

The Gateway logs such a request as an error, without token counts. The usual reader keeps only complete answers, so a team
whose clients all give up looks as if it had asked nothing, and F3 says OK. F3's method is not changed here.
"""
from collections import defaultdict
import json
from pathlib import Path
from statistics import median

from twinloop.f3_loop import Timed


def read_log(path: Path, target_s: float) -> list[Timed]:
    """As f3_loop.read_log, plus the requests that were given up. Without a first token, the wait until then counts as TTFT.

    Left out: requests that were refused, and those given up within `target_s` without a first token. They do not show
    that anybody waited too long."""
    kept, sizes = [], defaultdict(list)
    for line in path.read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        if str(r.get("probe", "0")) != "0":
            continue
        prompt, output, waited, ttft = (r.get(name) for name in ("prompt_tokens", "output_tokens", "e2e_s", "ttft_s"))
        if r.get("status") == "ok":
            if not (prompt and output):
                continue
            sizes[r["group"]].append((prompt, output))
        elif waited is None or r.get("http_code") not in (None, 200, 504):
            continue
        elif ttft is None:
            if waited <= target_s:
                continue
            ttft = waited
        kept.append((r["group"], r["ts_start"], prompt, output, ttft, waited))
    # Not one complete answer: nothing says how long the requests are. As one token each they explain no wait, so F3 blames no team.
    every = [size for own in sizes.values() for size in own] or [(1, 1)]
    usual = {group: [round(median(size[i] for size in sizes.get(group) or every)) for i in (0, 1)] for group, *_ in kept}
    return [Timed(group, at, prompt or usual[group][0], output or usual[group][1], ttft, None if waited is None else at + waited)
            for group, at, prompt, output, ttft, waited in kept]
