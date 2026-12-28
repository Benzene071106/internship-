"""The fair queue with and without `slots`, on simulated servers that differ from ours. SIMULATED, never measured.

    python scripts/fair_slots_sim.py [--spread 0.15] [--servers 40]

The bursts and marks are those of the GPU test (docs/fair_queue_gpu.md): the quiet team's TTFT p95 at most half, the total time at
most double.
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from pathlib import Path
from random import Random
from statistics import median
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.fair_queue_sim import SERVER  # noqa: E402
from scripts.policy_limits_check import measure  # noqa: E402
from stress.fair_queue_gpu import BURSTS, IDLE_COST_S, PRICE, PROTECTED, QUIET  # noqa: E402
from twinloop.f3_incident import CONSTANTS  # noqa: E402
from twinloop.policy_sim import Policy  # noqa: E402

QUEUES = {"off": None, "16384": (16384, {}), "24576": (24576, {}), "16384 + slots": (16384, {}, 512), "24576 + slots": (24576, {}, 512)}


def run(job):
    seed, spread = job
    random = Random(9000 + seed)
    engine = replace(SERVER, **{name: getattr(SERVER, name) * random.uniform(1 - spread, 1 + spread) for name in CONSTANTS})
    return {(burst, name): measure(((burst, name, Policy(name, {}, queue), QUIET, load), engine, seed, 1))
            for burst, load in BURSTS.items() for name, queue in QUEUES.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--spread", type=float, default=0.15)
    parser.add_argument("--servers", type=int, default=40)
    args = parser.parse_args()
    with ProcessPoolExecutor() as pool:
        servers = list(pool.map(run, [(seed, args.spread) for seed in range(args.servers)]))
    print("| Burst | Queue | Protected | Quiet p95, median (worst) | Total time on / off, median (worst) | Both marks |\n|---|---|---:|---:|---:|---:|")
    for burst in BURSTS:
        for name in QUEUES:
            quiet = [s[burst, name]["quiet_ttft_p95_s"] for s in servers]
            before = [s[burst, "off"]["quiet_ttft_p95_s"] for s in servers]
            price = [s[burst, name]["all_done_s"] / s[burst, "off"]["all_done_s"] for s in servers]
            safe = [q - b <= IDLE_COST_S if burst == "none" else q <= PROTECTED * b for q, b in zip(quiet, before)]
            both = sum(ok and cost <= PRICE for ok, cost in zip(safe, price))
            shown = ("", "") if name == "off" else (f"{sum(safe)} of {len(servers)}", f"{both} of {len(servers)}")
            print(f"| {burst} | {name} | {shown[0]} | {median(quiet):.2f} ({max(quiet):.2f}) s | {median(price):.2f} ({max(price):.2f}) | {shown[1]} |")


if __name__ == "__main__":
    main()
