"""Write monitoring/demo/requirements.txt: every package of the container image, with the hashes of its files.

Usage: python security/lock.py          (needs network; run it after changing requirements.in or requirements-ops.txt)
pip chooses the versions. The hashes of all Linux wheels come from PyPI, so the lock works on x86 and ARM.
"""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "monitoring/demo/requirements.in"
LOCK = ROOT / "monitoring/demo/requirements.txt"
TARGET = ["--python-version", "3.12", "--implementation", "cp", "--platform", "manylinux_2_28_x86_64",
          "--platform", "manylinux_2_17_x86_64", "--platform", "manylinux2014_x86_64", "--only-binary", ":all:"]
USABLE = re.compile(r"-(cp312-cp312|cp3\d+-abi3|(py2\.)?py3-none)-(any|manylinux.*)\.whl$")


def resolve():
    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder) / "report.json"
        subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--dry-run", "--ignore-installed", "--target", folder,
                        *TARGET, "--report", str(report), "-c", str(ROOT / "requirements-ops.txt"), "-r", str(SOURCE)], check=True)
        found = json.loads(report.read_text(encoding="utf-8"))["install"]
    return sorted((item["metadata"]["name"].lower().replace("_", "-"), item["metadata"]["version"]) for item in found)


def wheel_hashes(name, version):
    with urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=60) as reply:
        files = json.load(reply)["urls"]
    return sorted(file["digests"]["sha256"] for file in files if USABLE.search(file["filename"]))


def render(pins, hashes):
    lines = ["# Written by security/lock.py from requirements.in. Do not edit."]
    for name, version in pins:
        lines.append(" \\\n    ".join([f"{name}=={version}", *(f"--hash=sha256:{value}" for value in hashes(name, version))]))
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    LOCK.write_text(render(resolve(), wheel_hashes), encoding="utf-8", newline="\n")
    print(f"Wrote {LOCK.relative_to(ROOT)}")
