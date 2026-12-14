"""Import every non-test module with only the ops dependencies installed.

Fails when a module needs a package that the ops environment does not provide,
so a missing dependency shows up in CI instead of after a night run.
Modules that need the separate vLLM serving stack are reported but allowed.
"""
from __future__ import annotations

import importlib
import os
import subprocess
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Packages that live only in the vLLM serving environment, not the ops environment.
SERVING_ONLY = {"vllm", "transformers", "torch"}
SKIP_PARTS = {"tests"}


def modules() -> list[str]:
    files = subprocess.check_output(["git", "ls-files", "*.py"], cwd=ROOT, text=True).split()
    names = []
    for name in files:
        path = Path(name)
        # __main__ modules run their CLI on import, so they cannot be imported safely.
        if SKIP_PARTS & set(path.parts) or path.name in {"conftest.py", "__main__.py"}:
            continue
        names.append(".".join(path.with_suffix("").parts))
    return sorted(names)


def main() -> int:
    os.environ.setdefault("MPLBACKEND", "Agg")
    sys.path.insert(0, str(ROOT))
    failures, serving = [], []
    names = modules()
    for name in names:
        try:
            importlib.import_module(name)
        except ModuleNotFoundError as exc:
            missing = (exc.name or "").split(".")[0]
            if missing in SERVING_ONLY:
                serving.append(f"{name} (needs {missing})")
            else:
                failures.append(f"{name}: missing package '{exc.name}'")
        except Exception:  # noqa: BLE001 - report any import-time error
            failures.append(f"{name}: {traceback.format_exc(limit=1).strip().splitlines()[-1]}")
    print(f"checked {len(names)} modules")
    for line in serving:
        print(f"serving-only, allowed: {line}")
    for line in failures:
        print(f"FAIL {line}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
