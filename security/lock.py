"""Write the lock files: every package, indirect ones too, with the hashes of its files.

monitoring/demo/requirements.txt is the container image; requirements-ops.lock is the DGX ops environment, without vLLM.
requirements-vllm.lock is the next vLLM with everything our GPU jobs import (docs/vllm_upgrade.md).

Usage: python3.12 security/lock.py          (needs network; run it after changing requirements.in or requirements-ops.txt)
pip chooses the versions. The hashes of all Linux wheels come from PyPI, so the lock works on x86 and ARM.
"""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "monitoring/demo/requirements.in"
LOCK = ROOT / "monitoring/demo/requirements.txt"
OPS_LOCK = ROOT / "requirements-ops.lock"
VLLM_LOCK = ROOT / "requirements-vllm.lock"
TARGET = ["--python-version", "3.12", "--implementation", "cp", "--platform", "manylinux_2_28_x86_64",
          "--platform", "manylinux_2_17_x86_64", "--platform", "manylinux2014_x86_64", "--only-binary", ":all:"]
# Some of vLLM's packages have no wheel for the tags above. 2_34 needs Ubuntu 22.04 or newer.
VLLM_TARGET = [part for minor in range(5, 35) for part in ("--platform", f"manylinux_2_{minor}_x86_64")]
USABLE = re.compile(r"-(cp312-cp312|cp3\d+-abi3|(py2\.)?py3-none)-(any|manylinux.*)\.whl$")


def ops_packages():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    return [item.split(";")[0] for item in project["dependencies"] + project["optional-dependencies"]["ops"]]


def resolve(*wanted, options=("-c", str(ROOT / "requirements-ops.txt"))):
    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder) / "report.json"
        subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--dry-run", "--ignore-installed", "--target", folder,
                        *TARGET, "--report", str(report), *options, *wanted], check=True)
        found = json.loads(report.read_text(encoding="utf-8"))["install"]
    return sorted((item["metadata"]["name"].lower().replace("_", "-"), item["metadata"]["version"]) for item in found)


def wheel_hashes(name, version):
    with urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=60) as reply:
        files = json.load(reply)["urls"]
    return sorted(file["digests"]["sha256"] for file in files if USABLE.search(file["filename"]))


def render(pins, hashes, source="requirements.in"):
    lines = [f"# Written by security/lock.py from {source}. Do not edit."]
    for name, version in pins:
        lines.append(" \\\n    ".join([f"{name}=={version}", *(f"--hash=sha256:{value}" for value in hashes(name, version))]))
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    if sys.version_info[:2] != (3, 12):
        sys.exit("Run this with Python 3.12: pip applies the rules of the Python that runs it, and the locks are for 3.12.")
    LOCK.write_text(render(resolve("-r", str(SOURCE)), wheel_hashes), encoding="utf-8", newline="\n")
    OPS_LOCK.write_text(render(resolve(*ops_packages()), wheel_hashes, "pyproject.toml and requirements-ops.txt"), encoding="utf-8", newline="\n")
    # vLLM needs other versions than requirements-ops.txt pins, so it gets an environment of its own. The pip that
    # Python 3.12 brings has known flaws. zstandard unpacks the CUDA libraries.
    VLLM_LOCK.write_text(render(resolve("vllm==0.35.0", "pip", "zstandard", *ops_packages(), options=VLLM_TARGET), wheel_hashes, "pyproject.toml, for vLLM 0.35.0"),
                         encoding="utf-8", newline="\n")
    print(f"Wrote {LOCK.relative_to(ROOT)}, {OPS_LOCK.relative_to(ROOT)} and {VLLM_LOCK.relative_to(ROOT)}")
