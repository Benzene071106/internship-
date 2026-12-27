"""Did anyone else use the GPU while a sweep was measured? If it cannot be ruled out, nothing is scored.

    python scripts/gpu_alone.py <sweepdir>          # exit code 1 and the reason if not
    python scripts/gpu_alone.py --look ~/sweeps     # what older sweeps show: are process IDs visible, does memory stand still?

From inside our container nvidia-smi does not list processes of other containers (docs/evidence/gpu_access.md), so an
unchanged process list proves nothing. The memory in use counts everybody's. vLLM takes all of its memory before the first
cell. So during a sweep the memory must stand still, and our server must hold what it held in another sweep: that also
shows someone who came while the server was starting and stayed. What the GPU already held at the start is subtracted.

The launchers of the probes and of J6 use --memory <file>: a list of MiB readings that must stand still. With --server the
readings begin when our own server is ready. Then they may step up once: with 512 slots vLLM takes 616 MiB more at its first
load (seen in all three J6 runs of 25 December 2026). Afterwards they must stand still.
"""
import json
from pathlib import Path
from statistics import median
import sys

LIMIT_MIB = 400  # Clean sweeps did not move at all; one with a visitor moved by 18 GB (docs/evidence/shared_gpu_amendment.md).
GROWTH_MIB = 800  # The one step that our own server may take.
SERVER = ("model", "max_num_seqs", "batch_tokens")


def measured(sweep):
    """The samples taken during the measurements. Before the first cell the server is still starting."""
    rows = [json.loads(line) for line in (Path(sweep) / "gpu_samples.jsonl").read_text(encoding="utf-8").splitlines()]
    return [row for row in rows if row["cell"] is not None]


def steady_level(rows):
    """Median memory in MiB, or None if it moved."""
    memory = [row["memory_mib"] for row in rows]
    return median(memory) if memory and max(memory) - min(memory) <= LIMIT_MIB else None


def own_level(sweep):
    """What our server holds: the steady level minus what the GPU held before it started."""
    level = steady_level(measured(sweep))
    with (Path(sweep) / "gpu_samples.jsonl").open(encoding="utf-8") as file:
        first = json.loads(file.readline())
    return level and level - (first["memory_mib"] if first["cell"] is None else 0)


def server(sweep):
    settings = json.loads((Path(sweep) / "f1_grid_manifest.json").read_text(encoding="utf-8"))["settings"]
    return tuple(settings.get(key) for key in SERVER)


def others(sweep):
    """Steady levels of the other sweeps next to this one that ran the same server."""
    sweep, found = Path(sweep).resolve(), {}
    for path in sorted(sweep.parent.glob("*/gpu_samples.jsonl")):
        try:
            if path.parent != sweep and server(path.parent) == server(sweep) and (level := own_level(path.parent)):
                found[path.parent.name] = level
        except (OSError, ValueError, KeyError):
            continue
    return found


def require_alone(sweep):
    """Raise ValueError unless the samples rule out another user of the GPU."""
    rows = measured(sweep)
    if not rows:
        raise ValueError("no GPU sample was taken during the measurements: nothing is scored")
    manifest = json.loads((Path(sweep) / "f1_grid_manifest.json").read_text(encoding="utf-8"))
    if seen := manifest.get("others_computed"):
        raise ValueError(f"INVALID, someone else computed between two cells, first at {seen[0]['ts']}: nothing is scored")
    listed = {tuple(sorted(app.split(",")[1].strip() for app in row["compute_apps"])) for row in rows if row["compute_apps"]}
    if len(listed) > 1:
        raise ValueError(f"INVALID, the GPU processes changed: {sorted(listed)}: nothing is scored")
    level = steady_level(rows)
    if level is None:
        memory = [row["memory_mib"] for row in rows]
        raise ValueError(f"NOT CONFIRMED, GPU memory moved between {min(memory)} and {max(memory)} MiB: nothing is scored")
    level, same = own_level(sweep), others(sweep)
    if not any(abs(level - other) <= LIMIT_MIB for other in same.values()):
        raise ValueError(f"NOT CONFIRMED, our server seems to hold {level:.0f} MiB, and no other sweep of the same server held that ({same}): nothing is scored")


def still(memory):
    return max(memory) - min(memory) <= LIMIT_MIB


def memory_file_moved(path, own_growth=False):
    """True if the readings moved or one is missing. With own_growth, one step up is ours."""
    readings = Path(path).read_text(encoding="utf-8").split()
    if not readings or not all(reading.isdecimal() for reading in readings):
        return True
    memory = [int(reading) for reading in readings]
    return not (still(memory) or own_growth and any(
        still(memory[:i]) and still(memory[i:]) and 0 < median(memory[i:]) - median(memory[:i]) <= GROWTH_MIB for i in range(1, len(memory))))


def look(folder):
    for path in sorted(Path(folder).glob("*/gpu_samples.jsonl")):
        try:
            rows = measured(path.parent)
        except (ValueError, KeyError):
            print(f"{path.parent.name}: skipped, its samples cannot be read (a stopped sweep?)")
            continue
        if rows:
            memory = [row["memory_mib"] for row in rows]
            print(f"{path.parent.name}: process IDs in {sum(bool(row['compute_apps']) for row in rows)} of {len(rows)} samples, "
                  f"memory {min(memory)} to {max(memory)} MiB")


if __name__ == "__main__":
    if sys.argv[1] == "--look":
        look(sys.argv[2])
    elif sys.argv[1] in ("--memory", "--server"):
        raise SystemExit(memory_file_moved(sys.argv[2], sys.argv[1] == "--server"))
    else:
        try:
            require_alone(sys.argv[1])
        except (OSError, ValueError) as error:
            raise SystemExit(str(error))
        print("OK: nobody else held GPU memory during the measurements")
