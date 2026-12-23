"""Did anyone else use the GPU while a sweep was measured? If it cannot be ruled out, nothing is scored.

    python scripts/gpu_alone.py <sweepdir>          # exit code 1 and the reason if not
    python scripts/gpu_alone.py --look ~/sweeps     # what older sweeps show: are process IDs visible, does memory stand still?

From inside our container nvidia-smi does not list processes of other containers (docs/evidence/gpu_access.md), so an
unchanged process list proves nothing. The memory in use counts everybody's. vLLM takes all of its memory before the first
cell. So during a sweep the memory must stand still, and it must be what the same server held in another sweep: that also
shows someone who came while the server was starting and stayed.

The launchers of the probes and of J6 use --memory <file>: a list of MiB readings that must stand still.
"""
import json
from pathlib import Path
from statistics import median
import sys

LIMIT_MIB = 400  # less than a CUDA program takes just to start
SERVER = ("model", "max_num_seqs", "batch_tokens")


def measured(sweep):
    """The samples taken during the measurements. Before the first cell the server is still starting."""
    rows = [json.loads(line) for line in (Path(sweep) / "gpu_samples.jsonl").read_text(encoding="utf-8").splitlines()]
    return [row for row in rows if row["cell"] is not None]


def steady_level(rows):
    """Median memory in MiB, or None if it moved."""
    memory = [row["memory_mib"] for row in rows]
    return median(memory) if memory and max(memory) - min(memory) <= LIMIT_MIB else None


def server(sweep):
    settings = json.loads((Path(sweep) / "f1_grid_manifest.json").read_text(encoding="utf-8"))["settings"]
    return tuple(settings.get(key) for key in SERVER)


def others(sweep):
    """Steady levels of the other sweeps next to this one that ran the same server."""
    sweep, found = Path(sweep).resolve(), {}
    for path in sorted(sweep.parent.glob("*/gpu_samples.jsonl")):
        try:
            if path.parent != sweep and server(path.parent) == server(sweep) and (level := steady_level(measured(path.parent))):
                found[path.parent.name] = level
        except (OSError, ValueError, KeyError):
            continue
    return found


def require_alone(sweep):
    """Raise ValueError unless the samples rule out another user of the GPU."""
    rows = measured(sweep)
    if not rows:
        raise ValueError("no GPU sample was taken during the measurements: nothing is scored")
    listed = {tuple(sorted(app.split(",")[1].strip() for app in row["compute_apps"])) for row in rows if row["compute_apps"]}
    if len(listed) > 1:
        raise ValueError(f"INVALID, the GPU processes changed: {sorted(listed)}: nothing is scored")
    level = steady_level(rows)
    if level is None:
        memory = [row["memory_mib"] for row in rows]
        raise ValueError(f"NOT CONFIRMED, GPU memory moved between {min(memory)} and {max(memory)} MiB: nothing is scored")
    same = others(sweep)
    if not any(abs(level - other) <= LIMIT_MIB for other in same.values()):
        raise ValueError(f"NOT CONFIRMED, {level:.0f} MiB in use, and no other sweep of the same server held that ({same}): nothing is scored")


def memory_file_moved(path):
    """True if the readings moved or one is missing."""
    readings = Path(path).read_text(encoding="utf-8").split()
    if not readings or not all(reading.isdecimal() for reading in readings):
        return True
    memory = [int(reading) for reading in readings]
    return max(memory) - min(memory) > LIMIT_MIB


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
    elif sys.argv[1] == "--memory":
        raise SystemExit(memory_file_moved(sys.argv[2]))
    else:
        try:
            require_alone(sys.argv[1])
        except (OSError, ValueError) as error:
            raise SystemExit(str(error))
        print("OK: nobody else held GPU memory during the measurements")
