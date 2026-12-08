"""Record and verify the results of one B200 sweep."""
import csv
import json
import os
import sys
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen


def complete_levels(path, model):
    if not path.is_file():
        return []
    with path.open(encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file))
    if any(row.get("status") != "complete" or row.get("model") != model for row in rows):
        return []
    try:
        return [int(row["concurrency"]) for row in rows]
    except (KeyError, TypeError, ValueError):
        return []


def shape_result(path, model, levels, code):
    completed = complete_levels(path, model) if code in (0, 2) else []
    if completed == levels:
        return "complete", completed, ""
    if code == 2 and completed and completed == levels[:len(completed)]:
        with path.open(encoding="utf-8", newline="") as file:
            last_row = list(csv.DictReader(file))[-1]
        reason = f"loadtest exited 2 before completing levels {levels[len(completed):]}"
        if last_row.get("invalid_reason"):
            reason += f": {last_row['invalid_reason']}"
        return "early_stop", completed, reason
    return "failed", completed, f"loadtest exited {code} with incomplete results"


def verify_server(base_url, alias):
    key = os.environ.get("OPS_API_KEY")
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    request = Request(base_url + "/v1/models", headers=headers)
    try:
        with urlopen(request, timeout=5) as response:
            return any(model["id"] == alias for model in json.load(response)["data"])
    except (URLError, TimeoutError, ValueError, KeyError, TypeError):
        return False


def main():
    action, *args = sys.argv[1:]
    if action == "server":
        return 0 if verify_server(*args) else 1

    out = Path(args[0])
    manifest = out / "manifest.json"
    entries = json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else {}
    if action == "summary":
        incomplete = False
        for shape in args[1:]:
            entry = entries.get(shape, {})
            status = entry.get("status", "failed")
            print(f"{shape}: {status} (exit {entry.get('exit_code', 'unavailable')}) {entry.get('reason', '')}".rstrip())
            incomplete |= status != "complete"
        return int(incomplete)

    _, shape, levels_text, model, commit, tag, *result = args
    levels = [int(level) for level in levels_text.split(",")]
    points = out / f"points_{tag}.csv"
    expected = dict(shape=shape, levels=levels, model=model, git=commit)
    if action == "resume":
        entry = entries.get(shape, {})
        matches = (
            entry.get("status") == "complete"
            and all(entry.get(key) == value for key, value in expected.items())
            and complete_levels(points, model) == levels
        )
        return 0 if matches else 1

    code = int(result[0])
    source = Path(result[1]) if len(result) > 1 else None
    status, completed, reason = shape_result(source or points, model, levels, code)
    if len(result) > 2:
        status, reason = "failed", result[2]
    if source is not None and status in ("complete", "early_stop"):
        source.replace(points)
        summary = source.with_name(source.stem + "_summary.json")
        if summary.is_file():
            summary.replace(points.with_name(points.stem + "_summary.json"))
        requests = source.with_name(source.stem + "_requests.csv")
        if requests.is_file():
            requests.replace(out / f"requests_{tag}.csv")
    entries[shape] = dict(
        **expected, status=status, completed_levels=completed, exit_code=code, reason=reason,
    )
    temporary = manifest.with_suffix(".tmp")
    temporary.write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8")
    temporary.replace(manifest)
    return 0


if __name__ == "__main__":
    sys.exit(main())
