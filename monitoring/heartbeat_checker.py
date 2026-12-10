"""Check a trusted, locally available capture for recent Watchdog receipts."""
import argparse
import json
import math
from pathlib import Path
import sys
from time import sleep, time


def check(capture: Path, *, now: float, timeout_s: float) -> str | None:
    if not math.isfinite(now) or not math.isfinite(timeout_s) or timeout_s <= 0:
        raise ValueError("a positive finite heartbeat timeout is required")
    last = None
    try:
        with capture.open("rb") as file:
            for raw_line in file:
                # A live collector may stop mid-character until it finishes the record.
                if not raw_line.endswith(b"\n"):
                    continue
                line = raw_line.decode("utf-8")
                if not line.strip():
                    continue
                row = json.loads(line)
                alerts = row["payload"]["alerts"]
                if any(alert["status"] == "firing" and alert["labels"].get("alertname") == "Watchdog"
                       for alert in alerts):
                    received = float(row["received_ts"])
                    if not math.isfinite(received) or received > now:
                        return "Watchdog receipt timestamp is invalid or in the future"
                    last = received if last is None else max(last, received)
    except FileNotFoundError:
        return "Watchdog capture is missing"
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return "Watchdog capture could not be read"
    if last is None:
        return "No firing Watchdog receipt in capture"
    if now - last >= timeout_s:
        return f"Watchdog last received {now - last:.0f}s ago"
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path, required=True)
    parser.add_argument("--minutes", type=float, required=True)
    parser.add_argument("--poll-seconds", type=float, help="check continuously and print state changes")
    args = parser.parse_args()
    if not math.isfinite(args.minutes * 60) or args.minutes <= 0:
        parser.error("--minutes must be finite and positive")
    if args.poll_seconds is not None and (not math.isfinite(args.poll_seconds) or args.poll_seconds <= 0):
        parser.error("--poll-seconds must be finite and positive")
    prior = None
    while True:
        problem = check(args.capture, now=time(), timeout_s=args.minutes * 60)
        healthy = problem is None
        if prior != healthy:
            print("Watchdog healthy" if healthy else f"ALERT: {problem}",
                  file=sys.stdout if healthy else sys.stderr, flush=True)
        if args.poll_seconds is None:
            return int(not healthy)
        prior = healthy
        sleep(args.poll_seconds)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
