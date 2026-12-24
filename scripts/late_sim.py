"""What refusing late requests would do to the others during a burst. SIMULATED, never measured.

    python scripts/late_sim.py

The Gateway's own `Unread` class decides, the simulated B200 server answers. Nobody tries again.
"""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from enginesim import Request, quantile, simulate
from gateway.late import LateWarning, Unread
from scripts.fair_queue_sim import BURSTS, QUIET, SERVER


def replay(rows, setting=None, engine=SERVER, real=1.0):
    """(TTFT of every request sent to the server, number refused). `real`: true prompt tokens for each one the Gateway counts. The server works in order of arrival, so what comes
    later changes no first token that was already sent when a request arrives."""
    def serve(rows):
        return simulate([Request(at, max(1, round(prompt * real)), *rest) for at, prompt, *rest in rows], engine) if rows else []
    sent, refused = [], 0
    for row in sorted(rows):
        if setting:
            unread = Unread(setting.seconds_per_token)
            for (_, prompt, *_), done in zip(sent, serve(sent)):
                if done.first_token > row[0]:
                    unread.enter(prompt)
            if unread.tokens and unread.expect(row[1]) > setting.target_s:
                refused += 1
                continue
        sent.append(row)
    return [r.first_token - row[0] for row, r in zip(sent, serve(sent))], refused


def main():
    for name, burst in BURSTS.items():
        for setting in (None, LateWarning(refuse=True)):
            ttft, refused = replay(QUIET + burst, setting)
            print(json.dumps({"burst": name, "refuse": bool(setting), "requests": len(QUIET + burst), "refused": refused,
                              "in_time": sum(t <= 3 for t in ttft), "ttft_p95_s": round(quantile(ttft, 0.95), 2)}), flush=True)


if __name__ == "__main__":
    main()
