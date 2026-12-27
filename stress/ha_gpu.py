"""Two Gateways that share their limits through PostgreSQL, in front of a real vLLM. Plan and pass marks: docs/ha_gpu.md.

    bash scripts/ha_gpu.sh --base http://127.0.0.1:8000 --model NAME --pid PID --out DIR    # a quiet GPU, about 15 minutes
    python -m stress.ha_gpu --rehearse --out /tmp/ha                                        # a stand-in, judges nothing

DIR/result.json exists only if the measurement is complete. Exit code: 0 pass, 1 fail, 2 not complete.
"""
import asyncio
import os
from pathlib import Path
import shutil
import signal
import sys
import tempfile

from stress.fair_queue_gpu import alive, finish, new_folder, options, server
from stress.gateway_stress import ROOT
from stress.ha_drill import CAP, drill, problems

# Fixed before the run.
ROUNDS = 3
STEADY, PROMPT_WORDS, TOKENS, LONGER = 64, 250, 128, 6
RATE_KEPT = 0.8  # Answers per second without the database, as a share of the rate when nothing fails.


def judge(report):
    found = problems(report)
    usual = report["nothing_fails"]["answers_per_second"]
    for name in ("database_killed", "database_restored_from_backup"):
        if report[name]["answers_per_second"] < RATE_KEPT * usual:
            found.append(f"{name}: {report[name]['answers_per_second']} answers per second, {usual} when nothing fails")
    clients = report["gateway_killed"]["clients"]
    lost = sum(count for key, count in clients.items() if "cut_off" in key or "http_502" in key)
    if lost > STEADY + CAP:  # Each client has one request at a time.
        found.append(f"gateway_killed: {lost} answers lost")
    for name, part in report.items():
        if part["most_capped_at_once"] < CAP:
            found.append(f"{name}: the capped team never reached its limit, so the limit was not tested")
    return found


async def main(args):
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)  # PostgreSQL would outlive us.
    out, rounds = new_folder(args.out), []
    async with server(args, out) as base:
        for number in range(ROUNDS):
            with tempfile.TemporaryDirectory(prefix="ha-") as name:  # A short path: PostgreSQL's socket allows 107 characters.
                folder = Path(name)
                folder.chmod(0o755)
                (folder / "postgres").mkdir()
                try:
                    report = await drill(folder, base, args.model, STEADY, PROMPT_WORDS, TOKENS, LONGER)
                finally:
                    for log in (*folder.glob("*.log"), folder / "postgres" / "log"):
                        if log.exists():
                            shutil.copy(log, out / f"round-{number + 1}-{log.name}")
            if args.pid and not alive(args.pid):
                print("vLLM has stopped, so the measurement is not complete", flush=True)
                return 2
            rounds.append(report)
    checks = [{"round": number, "problems": found, "passed": not found} for number, found in enumerate(map(judge, rounds), 1)]
    return finish(args.out, {"verdict": "PASS" if all(row["passed"] for row in checks) else "FAIL", "checks": checks,
                             "vllm_log": args.vllm_log, "rounds": rounds}, args.rehearse)


if __name__ == "__main__":
    parser = options(__doc__)
    chosen = parser.parse_args()
    if chosen.rehearse == bool(chosen.base):
        parser.error("give --base or --rehearse")
    os.chdir(ROOT)
    sys.exit(asyncio.run(main(chosen)))
