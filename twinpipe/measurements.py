"""Exclude correctness-only artifacts from measurement consumers."""
import json
from pathlib import Path


def excluded(record):
    return isinstance(record, dict) and (record.get("mode") == "functional"
                                         or str(record.get("measurements_valid")).lower() == "false")


def excluded_path(path):
    path = Path(path)
    resolved = path.resolve()
    if any(part.startswith("functional-") for part in (*path.parts, *resolved.parts)):
        return True
    parents = (resolved, *resolved.parents) if resolved.is_dir() else resolved.parents
    for parent in parents:
        for name in ("queue_manifest.json", "manifest.json", "sweep_manifest.json", "summary.json"):
            manifest = parent / name
            if not manifest.is_file():
                continue
            data = json.loads(manifest.read_text(encoding="utf-8"))
            if excluded(data) or isinstance(data, dict) and excluded(data.get("settings")):
                return True
    return False
