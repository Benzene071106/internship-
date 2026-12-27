"""A GPU test in parts, so that a stopped one goes on with what is missing. scripts/holiday.sh then starts it with --resume.

A part is a folder. It gets its name only when it is finished, so what a stop cut off never counts. What is measured again is
decided by the time and by the GPU, never by a result.
"""
import asyncio
from contextlib import contextmanager
import json
import shutil
import time

MARGIN_S = 60  # The runner looks at the GPU every 5 seconds, so a visitor came a little before the time in its note.
LOOK_S = 1.5


@contextmanager
def part(out, name):
    folder, start = out / f"{name}.unfinished", time.time()
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    yield folder
    (folder / "times.json").write_text(json.dumps([start, time.time()]) + "\n", encoding="utf-8")
    folder.rename(out / name)


def missing(out, names):
    """The parts still to measure. One that a visitor may have disturbed is kept under another name and is missing again."""
    note = out / "disturbed"  # one Unix time per visitor, from the runner
    visits = [float(at) for at in note.read_text(encoding="utf-8").split()] if note.exists() else []
    for name in names:
        if (out / name).exists():
            start, end = json.loads((out / name / "times.json").read_text(encoding="utf-8"))
            if any(start <= visit <= end + MARGIN_S for visit in visits):
                (out / name).rename(out / f"{name}.disturbed-{start:.0f}")
    return [name for name in names if not (out / name).exists()]


async def require_idle_gpu():
    """Our server has nothing to do now, so any work on the GPU is somebody else's. The runner looks for the word PAUSED."""
    for _ in range(3):
        await asyncio.sleep(LOOK_S)
        look = await asyncio.create_subprocess_exec("nvidia-smi", "-i", "0", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits",
                                                    stdout=asyncio.subprocess.PIPE)
        used = (await look.communicate())[0].decode().strip()
        if used.isdecimal() and int(used) < 5:
            return
    raise SystemExit("PAUSED: somebody else is using the GPU. The finished parts are kept.")
