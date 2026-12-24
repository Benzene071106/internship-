"""Delete one tenant's data: python -m gateway.forget NAME --log requests.jsonl [--incidents DB] [--postmortems FOLDER]

Remove the tenant's keys first. It rewrites the finished request logs next to --log. The file of today belongs to the running
Gateway: add --current only while the Gateway is stopped. Stop the notifier before you use --incidents. An incident of this
tenant alone is deleted, and in one that others share the name becomes [deleted]. Open incidents stay until they are resolved.
Exit status 1 means that something is left to do.
"""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import tempfile

GONE = "[deleted]"


def replace(path, text):
    """Swap in new contents at once, with the old owner's access rights and time."""
    fd, staged = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        shutil.copystat(path, staged)
        if hasattr(os, "chown"):
            os.chown(staged, path.stat().st_uid, path.stat().st_gid)
        os.replace(staged, path)
    finally:
        Path(staged).unlink(missing_ok=True)


def clean_log(path, tenant):
    kept, removed = [], 0
    for line in path.read_bytes().splitlines(keepends=True):
        try:
            mine = json.loads(line).get("group") == tenant
        except (ValueError, AttributeError, RecursionError):  # Half a line, from a crash.
            mine = json.dumps(tenant).encode() in line
        removed += mine
        kept += [] if mine else [line]
    if removed:
        replace(path, b"".join(kept))
    return removed


def renamed(value, word):
    if isinstance(value, str):
        return word.sub(GONE, value)
    if isinstance(value, list):
        return [renamed(item, word) for item in value]
    return {key: renamed(item, word) for key, item in value.items()} if isinstance(value, dict) else value


def clean_incidents(path, folder, tenant):
    """Return how many were deleted, how many were changed, and how many are still open."""
    word, deleted, changed, still_open = re.compile(rf"(?<![\w-]){re.escape(tenant)}(?![\w-])"), 0, 0, 0
    with closing(sqlite3.connect(path)) as database, database:
        for key, status, data in database.execute("SELECT id, status, data FROM incidents").fetchall():
            row = json.loads(data)
            groups = [row["group"], *row.get("also_affects", [])]
            if renamed(row, word) == row:
                continue
            if status == "open":
                still_open += 1
                continue
            note = folder / f"{key}.md" if folder else None
            if set(groups) == {tenant}:
                database.execute("DELETE FROM incidents WHERE id = ?", (key,))
                deleted += 1
                if note:
                    note.unlink(missing_ok=True)
            else:
                database.execute("UPDATE incidents SET data = ? WHERE id = ?", (json.dumps(renamed(row, word)), key))
                changed += 1
                if note and note.is_file():
                    replace(note, word.sub(GONE, note.read_text(encoding="utf-8")).encode())
    with closing(sqlite3.connect(path)) as database:
        database.execute("VACUUM")  # Deleted rows otherwise stay readable in the file.
    return deleted, changed, still_open


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("tenant")
    parser.add_argument("--log", type=Path, required=True, help="log_path of the Gateway")
    parser.add_argument("--current", action="store_true", help="also today's file; the Gateway must be stopped")
    parser.add_argument("--incidents", type=Path, help="state of the notifier, which must be stopped")
    parser.add_argument("--postmortems", type=Path, help="postmortems folder of the notifier")
    args = parser.parse_args()
    if not args.tenant.strip():
        parser.error("name the tenant")
    if not args.log.parent.is_dir() or (args.incidents and not args.incidents.is_file()):
        parser.error("a file or folder does not exist")
    if args.postmortems and not args.incidents:
        parser.error("--postmortems needs --incidents")
    name = re.compile(re.escape(args.log.stem) + r"-\d{4}-\d\d-\d\d" + re.escape(args.log.suffix))
    left = 0
    for path in sorted(file for file in args.log.parent.iterdir() if name.fullmatch(file.name)):
        print(f"{path.name}: {clean_log(path, args.tenant)} rows deleted")
    if args.log.is_file():
        if args.current:
            print(f"{args.log.name}: {clean_log(args.log, args.tenant)} rows deleted")
        else:
            left = 1
            print(f"{args.log.name}: not touched, it is the Gateway's current file")
    if args.incidents:
        deleted, changed, still_open = clean_incidents(args.incidents, args.postmortems, args.tenant)
        left = left or still_open
        print(f"incidents: {deleted} deleted, {changed} shared ones changed, {still_open} open incident(s) not touched")
    print("Not covered: the audit log, metrics, traces, Console verdicts, messages already sent, and backups. See docs/data.md.")
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main())
