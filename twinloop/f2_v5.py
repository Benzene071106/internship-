"""Candidate F2 v5: v4 with a smaller upper margin where undisturbed GPU runs exist. No gate uses it.

v4 borrowed its upper margins from sweeps that shared the GPU with someone who computed (tier E and 8 December). In J7, J8 and
J9 no measured value was more than 0.5% above the simulated upper end itself (docs/evidence/f2_v5_prereg.md). So v5 adds 10% there instead of
29% to 77%. Lower estimates stay. So does everything without such a run: fixed clients at light load, and their inter-token latency.
"""
from dataclasses import replace
import json
from pathlib import Path

from twinloop import f2_v4 as v4

CONFIG = Path(__file__).resolve().parents[1] / "configs/f2_v5.json"
UPPER = json.loads(CONFIG.read_text(encoding="utf-8"))["upper_margin"]


def predict(prompt, output, level, config, kv_tokens=None, *, random_arrivals=False):
    """`config` is v4's. The same contract as `f2_v4.predict`."""
    estimate = dict(v4.predict(prompt, output, level, config, kv_tokens, random_arrivals=random_arrivals))
    load = level * (prompt + output) / (kv_tokens or config["engine"]["kv_tokens"])
    if random_arrivals or v4.zone(load) == "measured":
        margins = config["margins"]["light" if random_arrivals else "measured"]
        for metric in v4.TARGETS if random_arrivals else ("ttft",):
            estimate[metric] = replace(estimate[metric], upper=estimate[metric].upper / margins[metric][1] * UPPER)
    return estimate
