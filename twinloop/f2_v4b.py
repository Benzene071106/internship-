"""F2 v4b, a candidate that no gate uses: v4 for fixed clients, but the stated prompt length may be off by a few tokens.

In `enginesim`, as in the 18 December logs, a step is much slower when its token total is not a multiple of 4. With clients
that all start together one extra prompt token can move p95 by a factor of 2 or more, and nobody knows a prompt length to the
token. So the upper estimate is the highest over the next three lengths too. Everything else is v4.
Findings and test plan: docs/evidence/f2_light_prereg.md.
"""
from dataclasses import replace

from enginesim import Engine
from twinloop import f2_v4 as v4

EXTRA_TOKENS = (1, 2, 3)  # with 0: every remainder of 4


def predict(prompt: int, output: int, concurrency: int, config: dict, kv_tokens: int | None = None) -> dict[str, v4.Range]:
    engine = Engine(kv_tokens=kv_tokens or config["engine"]["kv_tokens"])
    margins = config["margins"][v4.zone(concurrency * (prompt + output) / engine.kv_tokens)]
    result = v4.predict(prompt, output, concurrency, config, kv_tokens)
    others = [v4.raw(prompt + extra, output, concurrency, engine) for extra in EXTRA_TOKENS]
    return {metric: replace(r, upper=max(r.upper, *(o[metric].upper * margins[metric][1] for o in others)))
            for metric, r in result.items()}
