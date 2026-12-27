"""What the Gateway's fair queue would do to a quiet team during another team's burst. SIMULATED, never measured.

    python scripts/fair_queue_sim.py

The real `FairQueue` class decides when each request goes to the simulated B200 server.
"""
import heapq
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from enginesim import Engine, Request, quantile, simulate
from gateway.fair_queue import FairQueue

SERVER = Engine(max_num_seqs=512, kv_tokens=477_504)
QUIET = [(i / 20, 286, 128, "quiet") for i in range(40)]
BURSTS = {
    "many chats": [(i / 300, 286, 128, "burst") for i in range(600)],
    "long prompts": [(i / 30, 3030, 32, "burst") for i in range(60)],
    "long answers": [(i / 350, 46, 600, "burst") for i in range(700)],
    "no burst": [],
}
LIMITS = (None, 32768, 24576, 16384, 8192)


def dispatch(rows, limit, engine=SERVER):
    """[(row, sent, first token, finish)]. Sending depends on first tokens and the other way round, so the server is
    replayed until nothing moves; time runs forward only, so each replay settles at least the next event."""
    rows = sorted(rows)
    if limit is None:
        return [(row, row[0], r.first_token, r.finish) for row, r in
                zip(rows, simulate([Request(*row) for row in rows], engine))]
    sent = {i: row[0] for i, row in enumerate(rows)}
    for _ in range(len(rows) + 1):
        order = sorted(sent, key=lambda i: (sent[i], i))
        results = dict(zip(order, simulate([Request(sent[i], *rows[i][1:]) for i in order], engine)))
        queue, new = FairQueue(limit), {}
        events = [(row[0], 1, i) for i, row in enumerate(rows)]
        heapq.heapify(events)
        while events:
            now, arrives, i = heapq.heappop(events)
            if arrives:
                queue.add(rows[i][3], rows[i][1], rows[i][2], i)
            else:
                queue.done(rows[i][1])
            for j in queue.ready():
                new[j] = now
                heapq.heappush(events, (max(now, results[j].first_token), 0, j))
        if new == sent:
            return [(rows[i], sent[i], results[i].first_token, results[i].finish) for i in range(len(rows))]
        sent = new
    raise RuntimeError("the replay did not settle")


def main():
    table = []
    for name, burst in BURSTS.items():
        for limit in LIMITS:
            done = dispatch(QUIET + burst, limit)
            row = {"burst": name, "max_pending_tokens": limit}
            for team in ("quiet", "burst") if burst else ("quiet",):
                row[f"{team}_ttft_p95_s"] = round(quantile([first - r[0] for r, _, first, _ in done if r[3] == team], 0.95), 2)
            row["all_done_s"] = round(max(finish for *_, finish in done), 1)
            table.append(row)
            print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
