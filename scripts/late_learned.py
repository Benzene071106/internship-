"""Would the late warning be better if the Gateway learned the real size of prompts? Page and pass marks: docs/f4_v5.md.

It reads the folder of scripts/late_probe.py and works out what the setting `learn_tokens` would have said at every arrival,
with the Gateway's own classes. No extra GPU time.

    python -m scripts.late_learned --plan         # the predictions, SIMULATED
    python -m scripts.late_learned --score DIR    # the late_probe folder, once
"""
import argparse
import json
from pathlib import Path
import random

import numpy as np

from enginesim import Request, simulate
from forecast import burst, evaluate
from gateway.late import SECONDS_PER_TOKEN, TARGET_S, PromptSize, Unread
from scripts import late_probe

WARM_UP = 300
SPREAD = 0.05  # assumed: how much the characters per token differ from prompt to prompt
SERVERS = {"as fitted": 1, "20% slower": 1.2, "15% faster": .85}


def estimates(rows, sizes):
    """What the Gateway had counted for each request. The log has only the real tokens, so sizes are matched by rank."""
    out = [0] * len(rows)
    for index, size in zip(sorted(range(len(rows)), key=lambda i: rows[i]["prompt_tokens"] or 0), sorted(sizes)):
        out[index] = size
    return out


def expected_waits(rows, sizes, learn):
    """The Gateway's expected wait at every arrival. It learns a prompt's real size only when that request has ended."""
    unread, size, leave, counted, waits = Unread(SECONDS_PER_TOKEN), PromptSize(), {}, {}, [0.0] * len(rows)
    events = []
    for i, row in enumerate(rows):
        at, end = row["ts_start"], row["ts_start"] + row["e2e_s"]
        events += [(at, 2, i), (end if row["ttft_s"] is None else at + row["ttft_s"], 0, i), (end, 1, i)]
    for _, what, i in sorted(events):
        group = rows[i]["group"]
        if what == 2:
            prompt = size.correct(group, sizes[i]) if learn else sizes[i]
            waits[i] = unread.expect(prompt)
            leave[i] = unread.enter(prompt)
        elif i in leave and what == 0:
            leave[i]()
        elif i in leave and rows[i]["prompt_tokens"]:
            size.learn(group, sizes[i], rows[i]["prompt_tokens"])
    return waits


def score(logs):
    """`logs`: (kind, seed) -> rows of the observing Gateway of that burst, with its warm-up and its check."""
    found = {"estimate": [], "learned": []}
    for (kind, seed), rows in logs.items():
        rows, name = sorted(rows, key=lambda row: row["ts_start"]), f"{kind}|{seed}"
        plan = {name: [row[1] for row in late_probe.trial(kind, seed)], f"check|{name}": [late_probe.CHECK]}
        sizes = [0] * len(rows)
        for group in {*plan, *(row["group"] for row in rows)}:
            own = [i for i, row in enumerate(rows) if row["group"] == group]
            planned = plan.get(group, [WARM_UP] * len(own))
            if len(planned) != len(own):
                raise ValueError(f"requests are missing in {group}: nothing is scored")
            for i, value in zip(own, estimates([rows[i] for i in own], planned)):
                sizes[i] = value
        judged = [i for i, row in enumerate(rows) if row["group"] == name and (row["ttft_s"] is not None or row["e2e_s"] > TARGET_S)]
        arrival, ttft = (np.array([np.nan if rows[i][key] is None else rows[i][key] for i in judged], float) for key in ("ts_start", "ttft_s"))
        for rule, parts in found.items():
            waits = np.array(expected_waits(rows, sizes, rule == "learned"))[judged]
            parts.append(burst.score((arrival, ttft, None), waits > TARGET_S, TARGET_S))
    result = {}
    for rule, parts in found.items():
        flags = burst.total(parts)
        result[rule] = {"verdict": "NO VERDICT" if flags["slow"] < burst.MIN_SLOW else
                        "PASS" if (flags["right"] or 0) >= burst.RIGHT and flags["found"] >= burst.FOUND
                        and flags["caught"] >= burst.BURSTS * flags["bursts"] else "FAIL", **flags}
    return result


def predict(kind, seed, step=1.0, real=late_probe.REAL):
    """The log of one burst on the simulated server."""
    rng = random.Random(f"sizes {kind} {seed}")
    rows = [(at - 60, WARM_UP, 16, "warm-up") for at in range(10)]
    rows += [(at, prompt, output, f"{kind}|{seed}") for at, prompt, output, _ in late_probe.trial(kind, seed)]
    rows.append((400, late_probe.CHECK, 16, f"check|{kind}|{seed}"))
    tokens = [max(1, round(prompt * real * rng.gauss(1, SPREAD))) for _, prompt, *_ in rows]
    done = simulate([Request(at, size, output) for (at, _, output, _), size in zip(rows, tokens)], evaluate.engine(step, 1))
    return [{"ts_start": at, "ttft_s": one.first_token - at, "e2e_s": one.finish - at, "prompt_tokens": size, "group": group}
            for (at, _, _, group), size, one in zip(rows, tokens, done)]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--plan", action="store_true")
    action.add_argument("--score", type=Path)
    args = parser.parse_args(argv)
    bursts = [(kind, seed) for kind in late_probe.KINDS for seed in late_probe.SEEDS]
    if args.score:
        late_probe.read(args.score)  # refuses a run that is not complete
        print(json.dumps(score({(kind, seed): late_probe_log(args.score, kind, seed) for kind, seed in bursts}), indent=1))
        return 0
    print("| Characters per token | Server | 4 per token: flags right | Late found | Verdict | Learned: flags right | Late found | Verdict |\n"
          "|---:|---|---:|---:|---|---:|---:|---|")
    for real in (late_probe.REAL, 1, 4 / 3):
        for name, step in SERVERS.items():
            result = score({one: predict(*one, step, real) for one in bursts})
            cells = " | ".join(f"{row['right']:.1%} | {row['found']:.0%} | {row['verdict']}" for row in result.values())
            print(f"| {4 / real:.1f} | {name} | {cells} |")
    return 0


def late_probe_log(out, kind, seed):
    path = out / late_probe.folder_of(kind, seed) / "observe.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


if __name__ == "__main__":
    raise SystemExit(main())
