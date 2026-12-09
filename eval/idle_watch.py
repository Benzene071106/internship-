"""Find observed idle intervals in Harshit's three-column GPU watch log."""
import argparse
import csv
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
import math
from pathlib import Path


REFERENCE_DAY = date(1970, 1, 1)


@dataclass(frozen=True)
class IdleWindow:
    start: datetime
    end: datetime
    samples: int
    dated: bool

    @property
    def seconds(self):
        return (self.end - self.start).total_seconds()


def at_utc(value: str, day: date) -> tuple[datetime, bool]:
    value = value.strip().removesuffix(" UTC").removesuffix("Z")
    try:
        stamp = datetime.fromisoformat(value)
        dated = True
    except ValueError:
        stamp = datetime.combine(day, time.fromisoformat(value))
        dated = False
    if stamp.utcoffset() not in (None, timedelta(0)):
        raise ValueError("timestamp is not UTC")
    return stamp.replace(tzinfo=timezone.utc), dated


def idle_windows(path: Path, *, max_gap_s: float = 6) -> list[IdleWindow]:
    if not math.isfinite(max_gap_s) or max_gap_s <= 0:
        raise ValueError("maximum gap must be positive and finite")
    windows = []
    previous = start = end = None
    samples = 0
    day = REFERENCE_DAY
    dated = None

    def finish():
        if samples >= 3:
            windows.append(IdleWindow(start, end, samples, dated))

    with path.open(encoding="utf-8", newline="") as file:
        for row in csv.reader(file):
            if not row or all(not part.strip() for part in row):
                continue
            if previous is None and row[0].strip().lower() in ("utc time", "utc", "timestamp"):
                continue
            try:
                raw_time, raw_memory, raw_util = (value.strip() for value in row)
                stamp, has_date = at_utc(raw_time, day)
                if dated is not None and has_date != dated:
                    raise ValueError("mixed timestamp formats")
                if previous is not None and not has_date and previous - stamp > timedelta(hours=12):
                    day += timedelta(days=1)
                    stamp += timedelta(days=1)
                if previous is not None and stamp <= previous:
                    raise ValueError("timestamps must increase")
                memory = float(raw_memory.removesuffix("MiB"))
                utilization = float(raw_util.removesuffix("%"))
                if not math.isfinite(memory) or memory < 0 or not 0 <= utilization <= 100:
                    raise ValueError("invalid GPU metric")
            except (TypeError, ValueError) as exc:
                raise ValueError(f"invalid idle-watch row: {row[0]!r}") from exc
            dated = has_date
            if previous is not None and (stamp - previous).total_seconds() > max_gap_s:
                finish()
                samples = 0
            previous = stamp
            if memory < 954 and utilization < 5:
                if not samples:
                    start = stamp
                end = stamp
                samples += 1
            else:
                finish()
                samples = 0
    finish()
    return windows


def describe(window: IdleWindow) -> str:
    def fmt(stamp):
        if window.dated:
            return stamp.isoformat().replace("+00:00", "Z")
        return f"day {(stamp.date() - REFERENCE_DAY).days + 1} {stamp.time().isoformat()} UTC"
    return f"{fmt(window.start)} -> {fmt(window.end)} | {window.seconds:g} s | {window.samples} samples"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", nargs="?", type=Path, default=Path.home() / "runs/idle_watch.log")
    parser.add_argument("--max-gap-s", type=float, default=6, help="split intervals at larger sampling gaps")
    args = parser.parse_args()
    try:
        windows = idle_windows(args.log, max_gap_s=args.max_gap_s)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if not windows:
        print("No qualifying idle windows.")
        return
    for window in windows:
        print(describe(window))
    print("Longest: " + describe(max(windows, key=lambda window: window.seconds)))


if __name__ == "__main__":
    main()
