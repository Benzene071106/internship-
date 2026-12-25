"""Is the Gateway's request log complete? A row that is missing looks to the twin like a request that never came, so the real
server seems slower than the model, or idle. Here a lost row is told apart from a change of the server.

Every row has a number, `seq`, that also counts the rows that could not be written. Logs from before it was added can show
unreadable lines and a clock that went back, but not a lost row.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Iterable

CLOCK_BACK_S = 2.0  # rows are written when requests end, so their times rise, give or take the moment of writing
STALE_S = 60.0


@dataclass(frozen=True)
class Hole:
    start: float
    end: float
    why: str


def finished(row) -> float:
    return row["ts_start"] + (row.get("e2e_s") or 0)


def read_log(paths: Iterable[Path]) -> tuple[list[dict], list[Hole]]:
    """All rows of the files, in the order given, and the times for which rows are missing or wrong."""
    rows, holes = [], []
    for path in paths:
        before, unreadable = None, 0  # The previous row of this file. Files can come from several Gateways.
        for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                row = json.loads(line)
                if not isinstance(row["group"], str) or finished(row) < row["ts_start"] or (row.get("ttft_s") or 0) < 0:
                    raise ValueError
            except (ValueError, TypeError, KeyError):
                unreadable += 1
                continue
            if before is not None:
                # What is missing arrived before it would have been written: as long before as the requests around it took.
                start, end = min(before["ts_start"], finished(before)), finished(row)
                step = row["seq"] - before["seq"] if "seq" in row and "seq" in before else None
                if step is not None and step <= 0:
                    holes.append(Hole(start, max(start, row["ts_start"]), "the Gateway was restarted"))
                elif step is not None and step > 1:
                    holes.append(Hole(start, end, f"{step - 1} rows are missing"))
                elif unreadable and step is None:
                    holes.append(Hole(start, end, f"{unreadable} lines are unreadable"))
                if step != 0 and finished(row) < finished(before) - CLOCK_BACK_S and (step is None or step > 0):
                    holes.append(Hole(row["ts_start"], finished(before), "the clock went back"))
            before, unreadable = row, 0
            rows.append(row)
    return rows, holes


def hole_in(holes: Iterable[Hole], start: float, end: float) -> str | None:
    """Why the log says too little about this time, or None."""
    return next((hole.why for hole in holes if hole.start < end and hole.end >= start), None)


def doubts(rows: list[dict], holes: Iterable[Hole], window_s: float, now: float | None = None) -> str | None:
    """Why the last `window_s` seconds of the log do not describe the server, or None. With `now`, the log has to be fresh."""
    if not rows:
        return "it has no requests"
    last = max(map(finished, rows))
    if now is not None and now - last > STALE_S:
        return (f"its newest row is {now - last:.0f} s old. Either nothing has finished since (see GatewayStalled), or the Gateway "
                "cannot write it (see GatewayRequestLogFailing)")
    if now is not None and last - now > CLOCK_BACK_S:
        return f"its newest row is {last - now:.0f} s in the future: the clocks differ"
    end = max(row["ts_start"] for row in rows)
    return hole_in(holes, end - window_s, last)
