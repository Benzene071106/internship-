"""Was our vLLM the only thing that came or went on the GPU while a sweep was measured? If not, the plans say INVALID.

    python scripts/gpu_alone.py <sweepdir>    # exit code 1 and the reason if not
"""
import json
from pathlib import Path
import sys


def require_alone(sweep):
    """Raise ValueError unless every sample taken during the measurements lists the same GPU processes."""
    first = None
    for line in (Path(sweep) / "gpu_samples.jsonl").read_text(encoding="utf-8").splitlines():
        sample = json.loads(line)
        # Before the first cell the server is still starting. An empty list is a failed reading, because our server is there.
        if sample["cell"] is None or not sample["compute_apps"]:
            continue
        pids = {app.split(",")[1].strip() for app in sample["compute_apps"]}
        first = first or pids
        if pids != first:
            raise ValueError(f"INVALID: GPU processes changed at {sample['ts']} from {sorted(first)} to {sorted(pids)}: nothing is scored")
    if first is None:
        raise ValueError("gpu_samples.jsonl lists no GPU process, so nobody can tell whether the GPU was shared: nothing is scored")


if __name__ == "__main__":
    try:
        require_alone(sys.argv[1])
    except (OSError, ValueError) as error:
        raise SystemExit(str(error))
    print("OK: the same GPU processes from the first cell to the last")
