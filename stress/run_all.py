"""Run CPU-only Ops Pre-flight stress scenarios and collate evidence."""
import argparse
import asyncio
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import mkdtemp
from time import monotonic

from stress.gateway_stress import FD_LIMIT, RSS_MIB_LIMIT, TASK_LIMIT, run_gateway
from stress.queue_stress import run_queue
from stress.replay_soak import run_day


SEVERITY = {"GW-ST-01": "CRITICAL", "GW-ST-02": "HIGH", "GW-ST-03": "CRITICAL",
            "Q-ST-01": "CRITICAL", "F4-ST-01": "HIGH"}


def run(out, full):
    started = monotonic()
    out.mkdir(parents=True, exist_ok=True)
    workspace = Path(mkdtemp(prefix="full-" if full else "quick-", dir=out)).resolve()
    print(f"Evidence will be written to {workspace}", flush=True)
    print(f"Leak limits: RSS +{RSS_MIB_LIMIT} MiB; file descriptors +{FD_LIMIT}; "
          f"idle asyncio tasks +{TASK_LIMIT}; inflight must return to zero", flush=True)
    evidence, failures = {}, []
    for name, scenario in (
        ("gateway", lambda: asyncio.run(run_gateway(workspace / "gateway", full))),
        ("queue", lambda: run_queue(workspace / "queue", full)),
        ("replay_day", lambda: asyncio.run(run_day(workspace / "replay-day", full))),
    ):
        try:
            evidence[name] = scenario()
        except Exception as exc:
            failures.append(f"{name}: {type(exc).__name__}: {exc}")
        print(f"{name}: {'recorded' if name in evidence else 'scenario failed'}", flush=True)
    tests = subprocess.run([sys.executable, "-m", "pytest", "-q", "-rxX", "tests/stress_regressions"],
                           text=True, encoding="utf-8", errors="replace", capture_output=True,
                           timeout=120 if full else 50)
    (workspace / "pytest.txt").write_text(tests.stdout + tests.stderr, encoding="utf-8")
    findings = {bug: SEVERITY[bug] for bug in set(re.findall(r"(?m)^XFAIL .*? - (\S+)", tests.stdout))
                if bug in SEVERITY}
    if tests.returncode:
        failures.append(f"pytest exited {tests.returncode}")
    queue = evidence.get("queue", {})
    failures.extend(f"queue/{case}: {error}" for case, error in queue.get("scenario_errors", {}).items())
    if queue.get("stale_gateway_stopped") is False:
        failures.append("queue did not stop its stale synthetic gateway")
    gateway = evidence.get("gateway", {})
    if gateway.get("inflight_zero") is False:
        failures.append("gateway inflight did not drain")
    if gateway.get("log_lines_match") is False:
        failures.append("gateway request log line count did not match routed attempts")
    if any(value is False for value in gateway.get("steady_checks", {}).values()):
        failures.append("gateway exceeded a stated steady-load resource limit")
    if evidence.get("replay_day", {}).get("memory_flat") is False:
        failures.append("replay exceeded its stated memory limit")
    elapsed = monotonic() - started
    if not full and elapsed > 180:
        failures.append("quick profile exceeded 180 s")
    result = {"mode": "full" if full else "quick", "source": "synthetic",
              "wall_s": elapsed, "findings": findings, "scenario_failures": failures, **evidence}
    (workspace / "stress_results.json").write_text(json.dumps(result, indent=2, allow_nan=False), encoding="utf-8")
    print(tests.stdout, end="")
    print(json.dumps({"wall_s": round(elapsed, 2), "findings": findings, "scenario_failures": failures}, indent=2))
    return int(bool(failures) or "CRITICAL" in findings.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--quick", action="store_true")
    mode.add_argument("--full", action="store_true")
    parser.add_argument("--out", type=Path, default=Path("out/stress"))
    args = parser.parse_args()
    raise SystemExit(run(args.out, args.full))


if __name__ == "__main__":
    main()
