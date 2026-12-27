"""Run pip-audit and fail on any known vulnerability that is not allow-listed and unexpired.

Usage: python security/pip_audit_gate.py [pip-audit arguments]
pip-audit data has no severity, so every known vulnerability fails the gate (stricter than "critical or high").
"""
from datetime import date, timedelta
from pathlib import Path
import subprocess
import sys

import yaml

ALLOW = Path(__file__).with_name("pip_allow.yaml")
MAX_DAYS = 90


def allowed(path=ALLOW, today=None):
    today = today or date.today()
    entries = yaml.safe_load(path.read_text(encoding="utf-8")).get("allow")
    if not isinstance(entries, list):
        raise ValueError("allow must be a list")
    ids = []
    for entry in entries:
        if (not isinstance(entry, dict) or entry.keys() != {"id", "reason", "expires"}
                or not all(isinstance(entry[name], str) and entry[name] for name in ("id", "reason"))
                or not isinstance(entry["expires"], date)):
            raise ValueError(f"Invalid allow entry: {entry!r}")
        if entry["expires"] < today:
            raise ValueError(f"Allow entry {entry['id']} expired on {entry['expires']}")
        if entry["expires"] > today + timedelta(days=MAX_DAYS):
            raise ValueError(f"Allow entry {entry['id']} expires more than {MAX_DAYS} days ahead")
        ids.append(entry["id"])
    return ids


def command(ids, arguments):
    return [sys.executable, "-m", "pip_audit", "--progress-spinner", "off", *[a for i in ids for a in ("--ignore-vuln", i)], *arguments]


def main(arguments):
    try:
        ids = allowed()
    except (OSError, ValueError, yaml.YAMLError) as error:
        print(f"pip-audit gate: {error}", file=sys.stderr)
        return 2
    return subprocess.run(command(ids, arguments), check=False).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
