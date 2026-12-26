import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="DGX launcher uses Linux tools")


def git(folder, *args):
    return subprocess.check_output(["git", "-C", folder, "-c", "user.name=t", "-c", "user.email=t@t", *args], text=True).strip()


@pytest.fixture
def clone(tmp_path):
    """A clone of main, and the commit of a branch that the clone has not fetched yet."""
    origin = tmp_path / "origin"
    (origin / "scripts").mkdir(parents=True)
    (origin / "scripts/at_commit.sh").write_text((ROOT / "scripts/at_commit.sh").read_text())
    (origin / "what").write_text("main")
    for args in (["init", "-q", "-b", "main"], ["add", "."], ["commit", "-qm", "1"], ["config", "uploadpack.allowReachableSHA1InWant", "true"]):
        git(origin, *args)
    subprocess.run(["git", "clone", "-q", origin, tmp_path / "clone"], check=True)
    git(origin, "checkout", "-qb", "branch")
    (origin / "what").write_text("branch")
    git(origin, "commit", "-qam", "2")

    def run(commit, *command):
        return subprocess.run(["bash", "clone/scripts/at_commit.sh", commit, *command], cwd=tmp_path, capture_output=True, text=True,
                              env={**os.environ, "HOME": str(tmp_path)})
    return tmp_path, git(origin, "rev-parse", "HEAD"), run


def test_the_command_runs_at_its_commit_and_main_stays(clone):
    home, commit, run = clone
    for _ in range(2):
        result = run(commit, "bash", "-c", 'cat what; echo " $*"; [[ $APPROVED_COMMIT == "$(git rev-parse HEAD)" ]] && exit 3', "x", "--out", "/a b")
        assert (result.returncode, result.stdout) == (3, "branch --out /a b\n"), result.stderr
    assert (home / "clone/what").read_text() == "main" and git(home / "clone", "status", "--porcelain") == ""


def test_a_changed_folder_or_a_short_hash_runs_nothing(clone):
    home, commit, run = clone
    assert run(commit[:7], "true").returncode == 2
    run(commit, "true")
    (home / f"at-{commit[:7]}/what").write_text("changed")
    assert run(commit, "true").returncode == 2


def test_the_list_names_full_commits():
    for line in (ROOT / "configs/holiday_tests.txt").read_text().splitlines():
        if "at_commit" in line:
            assert re.search(r"at_commit\.sh [0-9a-f]{40} (python3|bash) ", line), line
