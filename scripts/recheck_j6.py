"""Check a J6 run again after the launcher rejected it only because our own server grew by 616 MiB at its first load.

    python scripts/recheck_j6.py ~/sweeps/dgx-f3-coalitions-<the first run of 25 December>

Rule, written on 25 December 2026 before anyone read a result: docs/evidence/f3_v4_prereg.md. J6 is measured again, and that
run counts. Only if it is not complete by 30 December, the first of the three rejected runs counts instead. Prints no result of F3. The old manifest stays as manifest-rejected.json.
"""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import f3_cases  # noqa: E402
from scripts.gpu_alone import memory_file_moved  # noqa: E402

GROWTH = "one step of our own server allowed, docs/evidence/f3_v4_prereg.md, 25 December 2026"


def first_run(folder):
    runs = sorted(path.parents[1].name for path in folder.parent.glob("dgx-f3-coalitions-20261225T*/coalitions/f3_cases.jsonl"))
    return bool(runs) and runs[0] == folder.name


def recheck(folder):
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    if manifest["status"] != "failed":
        raise ValueError(f"the manifest says {manifest['status']}, not failed")
    if any('"status": "completed"' in path.read_text(encoding="utf-8") for path in folder.parent.glob("dgx-f3-coalitions-*/manifest.json")
           if (path.parent / "coalitions/f3_cases.jsonl").is_file()):
        raise ValueError("another run of J6 is complete, and that one counts")
    if not first_run(folder):
        raise ValueError("this is not the first run of 25 December, and only that one may count")
    if memory_file_moved(folder / "gpu-memory.txt", own_growth=True) or memory_file_moved(folder / "gpu-memory-idle.txt"):
        raise ValueError("someone else may have used the GPU")
    if "Traceback" in (folder / "coalitions.log").read_text(encoding="utf-8"):
        raise ValueError("the measurement itself failed")
    f3_cases.load(folder / "coalitions/f3_cases.jsonl")  # stops if a case is incomplete or a request failed
    (folder / "manifest.json").rename(folder / "manifest-rejected.json")
    (folder / "manifest.json").write_text(json.dumps({**manifest, "status": "completed", "memory_rule": GROWTH}, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    try:
        recheck(Path(sys.argv[1]).resolve())
    except (OSError, ValueError, KeyError, SystemExit) as error:
        raise SystemExit(f"NOT ACCEPTED, nothing changed: {error}")
    print("accepted; it can be scored now, once")
