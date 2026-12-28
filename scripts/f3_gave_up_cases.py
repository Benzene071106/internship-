"""F3 v7 with the usual log reader and with the one that sees given-up requests (docs/evidence/f3_gave_up_prereg.md). MODELED.

The incidents are those of f3_clients_cases.py with new seeds. AIML and every other
team with little traffic give up after 30 s. The flood waits, because the simulator cannot take a request back.
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
from functools import partial
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import f3_clients_cases as cases  # noqa: E402
from scripts.f3_cases import TARGET_S  # noqa: E402
from twinloop import f3_crowds, f3_gave_up, f3_loop  # noqa: E402

PATIENCE_S, LITTLE = 30.0, 0.3
SEEDS = {"try": range(100_000, 100_100), "judge": range(103_000, 103_400)}  # used up: 101000 to 101399 (commit b628616) and 102000 to 102399 (78952bb)


def record(r, patience=None):
    """The Gateway's log line for one simulated request."""
    line = {"group": r.tenant, "ts_start": r.arrival, "probe": "0", "status": "ok", "http_code": 200, "prompt_tokens": r.prompt,
            "output_tokens": r.output, "ttft_s": r.ttft, "e2e_s": r.finish - r.arrival}
    if patience and line["e2e_s"] > patience:
        began = r.ttft <= patience
        line |= {"status": "error", "http_code": 200 if began else None, "prompt_tokens": None, "output_tokens": None,
                 "ttft_s": r.ttft if began else None, "e2e_s": patience}
    return line


class Reader:
    """F3 v7 on what this reader finds in the Gateway's log."""

    def __init__(self, read, impatient):
        self.read, self.impatient = read, impatient

    def explain(self, rows, targets, engine, start):
        with TemporaryDirectory() as folder:
            log = Path(folder) / "gateway.jsonl"
            log.write_text("".join(json.dumps(record(r, PATIENCE_S if r.tenant in self.impatient else None)) + "\n" for r in rows), encoding="utf-8")
            seen = self.read(log)
        if not any(r.tenant == cases.VICTIM and r.arrival >= start for r in seen):  # F3 has nothing to say about the team
            return {"victims": {cases.VICTIM: {"answer": "OK"}}, "clients": {}, "server_time_factor": None}
        return f3_crowds.explain(seen, targets, engine, start)


def one(seed):
    little = lambda plan: "rate" in plan and plan["rate"] * (plan["shape"][0] + 3 * plan["shape"][1]) < LITTLE * 18_000
    impatient = {t for t, plan in cases.incident(seed)[1].items() if t == cases.VICTIM or little(plan)}
    cases.METHODS = {"usual": Reader(f3_loop.read_log, impatient), "gave_up": Reader(partial(f3_gave_up.read_log, target_s=TARGET_S), impatient)}
    return cases.one(seed, tuple(cases.METHODS))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=SEEDS)
    parser.add_argument("--rows", type=Path, required=True)
    args = parser.parse_args()
    with ProcessPoolExecutor() as pool, args.rows.open("x", encoding="utf-8") as file:
        rows = [r for r in pool.map(one, SEEDS[args.command]) if r]
        file.writelines(json.dumps(r) + "\n" for r in rows)
    cases.METHODS = dict.fromkeys(("usual", "gave_up"))
    print(json.dumps({"status": "MODELED", "whole_incident": cases.summary([r for r in rows if not r["window"]]),
                      "last_minutes": cases.summary([r for r in rows if r["window"]])}, indent=2))


if __name__ == "__main__":
    main()
