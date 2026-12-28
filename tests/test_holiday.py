import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="DGX launcher uses Linux tools")


@pytest.fixture
def dgx(tmp_path):
    """A home folder like the DGX's. `test_x` writes its name down; what it does is in the file `$HOME/x`."""
    clone = tmp_path / "clone"
    for folder in ("scripts", "configs", "b200"):
        (clone / folder).mkdir(parents=True)
    shutil.copy(ROOT / "scripts/holiday.sh", clone / "scripts")
    (clone / "job").write_text("""
name=$1; shift
while (( $# )); do case $1 in --out) out=$2; shift ;; --resume) resume=" again" ;; --base) base=" $2" ;; esac; shift; done
echo "$name$base$resume ${SHARED_BASELINE_MIB:-none}" >> "$HOME/ran"
source "$HOME/$name"
""")
    (clone / "b200/full_sweep.sh").write_text("""
trap 'echo 15324 > "$HOME/used"; exit 0' TERM
mkdir -p "$OUT"; echo 173530 > "$HOME/used"
printf '%s\\n' http://127.0.0.1:8000 alias 1 0 GPU-1 /the/vllm.log > "$OUT/queue-server.ready"
while :; do sleep 0.05; done
""")
    for name, body in {
        "git": 'case "$*" in *heads/main*) printf "%s\\trefs/heads/main\\n" "$(cat "$HOME/main")" ;; ls-remote*) printf "%s\\trefs/tags/holiday-approved\\n" "$(cat "$HOME/tag")" ;;\n'
               '"rev-parse HEAD") cat "$HOME/head" ;; rev-parse*) cut -c1-7 "$HOME/head" ;; pull*) cp "$HOME/main" "$HOME/head" ;; esac',
        "nvidia-smi": 'if [[ $* == *utilization* ]]; then echo "$(cat "$HOME/used"), 0"; else cat "$HOME/used"; fi',
    }.items():
        path = tmp_path / "bin" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"#!/bin/bash\n{body}\n")
        path.chmod(0o755)
    (tmp_path / "used").write_text("15324\n")
    for name in ("main", "tag", "head"):
        (tmp_path / name).write_text("a" * 40 + "\n")
    good = 'echo "{}" > "$out/result.json"\n'
    for name in ("one", "two", "worst"):
        (tmp_path / name).write_text(good)
    (clone / "configs/holiday_tests.txt").write_text("# name|slots|minutes|command\none|512|10|bash job one\ntwo|0|10|bash job two\nworst|0|90|bash job worst\n")

    def run(seconds=6, **env):
        """The script never ends by itself before its deadline, so the deadline is close."""
        now = int(subprocess.check_output(["date", "+%s"], text=True))
        base = {k: v for k, v in os.environ.items() if k != "SHARED_BASELINE_MIB"}
        result = subprocess.run(["bash", "scripts/holiday.sh"], cwd=clone, capture_output=True, text=True, timeout=60, env={
            **base, "HOME": str(tmp_path), "PATH": f"{tmp_path}/bin:/usr/bin:/bin", "SAMPLE_S": "0", "QUIET_SAMPLES": "2", "WATCH_S": "0.1",
            "POLL_S": "0.2", "IDLE_S": "0.2", "END": str(now + seconds), "NIGHT": f"{now + 90000} {now + 99999}", **env})
        assert "syntax error" not in result.stderr, result.stderr
        ran = tmp_path / "ran"
        return ran.read_text().splitlines() if ran.exists() else [], result.stdout
    return tmp_path, run


def test_each_test_runs_once_and_the_worst_case_waits_for_its_night(dgx):
    home, run = dgx
    ran, out = run()
    assert ran == ["one http://127.0.0.1:8000 15324", "two 15324"], out
    assert "the time is over" in out and (home / "used").read_text() == "15324\n"


def test_the_worst_case_goes_when_its_night_has_come_and_nothing_may_run_into_it(dgx):
    _, run = dgx
    now = int(subprocess.check_output(["date", "+%s"], text=True))
    assert run(NIGHT=f"{now + 600} {now + 9000}", seconds=2)[0] == []
    assert run(NIGHT=f"{now - 60} {now + 9000}")[0][-1] == "worst 15324"


def test_without_the_approval_nothing_runs_and_a_new_version_is_fetched(dgx):
    home, run = dgx
    (home / "main").write_text("b" * 40 + "\n")
    ran, out = run(seconds=2)
    assert ran == [] and "waiting for the tag" in out
    (home / "tag").write_text("b" * 40 + "\n")
    ran, out = run()
    assert len(ran) == 2 and "version bbbbbbb" in out


def test_a_visitor_stops_the_test_and_it_goes_on_later(dgx):
    home, run = dgx
    (home / "one").write_text('if [[ ! $resume ]]; then echo 190000 > "$HOME/used"; echo "{}" > "$out/result.json"; sleep 30; fi\necho "{}" > "$out/result.json"\n')
    ran, out = run(seconds=10)
    assert "someone else came" in out and ran[:2] == ["one http://127.0.0.1:8000 15324", "one http://127.0.0.1:8000 again 15324"], out
    assert (home / "sweeps/holiday-one/disturbed").exists() and (home / "sweeps/holiday-one/result.json").exists()


def test_a_broken_test_gets_three_starts_per_version_and_does_not_block_the_next(dgx):
    home, run = dgx
    (home / "one").write_text("exit 1\n")
    ran, _ = run()
    assert [line.split()[0] for line in ran] == ["one"] * 3 + ["two"]
    for name in ("main", "tag"):
        (home / name).write_text("c" * 40 + "\n")
    assert [line.split()[0] for line in run()[0][4:]] == ["one"] * 3


@pytest.mark.parametrize(("says", "starts"), [("PAUSED", 5), ("INVALID", 1)])
def test_a_visitor_costs_no_start_and_an_invalid_run_is_not_repeated(dgx, says, starts):
    home, run = dgx
    (home / "one").write_text(f'echo {says}; if (( $(wc -l < "$HOME/ran") > 4 )); then echo "{{}}" > "$out/result.json"; fi\n')
    assert [line.split()[0] for line in run(seconds=12)[0]] == ["one"] * starts + ["two"]


def test_the_stop_file_ends_a_running_test_and_our_server(dgx):
    home, run = dgx
    (home / "one").write_text('touch "$HOME/holiday.stop"; sleep 30\n')
    ran, out = run()
    assert len(ran) == 1 and "stopped by ~/holiday.stop" in out and (home / "used").read_text() == "15324\n"
    assert not (home / "sweeps/holiday-one/result.json").exists()


def test_a_busy_gpu_is_not_touched_and_an_empty_one_uses_the_original_gate(dgx):
    home, run = dgx
    (home / "used").write_text("24108\n")
    assert run(seconds=2)[0] == []
    (home / "used").write_text("936\n")
    (home / "one").unlink()
    (home / "one").write_text('echo "{}" > "$out/result.json"\n')
    assert run()[0][0] == "one http://127.0.0.1:8000 none"


def test_a_test_of_several_rounds_is_called_again_and_knows_when_the_worst_case_comes(dgx):
    home, run = dgx
    (home / "clone/configs/holiday_tests.txt").write_text("rounds|0|210|bash job rounds scripts/holiday_sweeps.sh\n")
    (home / "rounds").write_text('date -d "$END_BY" +%s >> "$HOME/end_by"; (( $(wc -l < "$HOME/end_by") >= 5 )) || exit 3; echo "{}" > "$out/result.json"\n')
    now = int(subprocess.check_output(["date", "+%s"], text=True))
    ran, out = run(NIGHT=f"{now + 6000} {now + 9000}")  # A whole round would run into the night, but it measures what fits.
    assert len(ran) == 5 and "no result" not in out, out
    assert set((home / "end_by").read_text().split()) == {str(now + 6000 - 3600)}


def test_a_test_that_only_asks_for_another_round_ends_some_time(dgx):
    home, run = dgx
    (home / "clone/configs/holiday_tests.txt").write_text("two|0|10|bash job two\n")
    (home / "two").write_text("exit 3\n")
    assert len(run(seconds=12)[0]) == 20


@pytest.mark.parametrize("line", [x for x in (ROOT / "configs/holiday_tests.txt").read_text().splitlines() if not x.startswith("#")])
def test_every_listed_test_takes_the_arguments_of_the_runner(line):
    """--resume comes only with the second start, so a test that does not know it would fail first on the DGX."""
    name, slots, minutes, command = line.split("|")
    assert int(minutes) > 0
    words = command.split()
    wanted = ["--out", "--resume", *(("--base", "--model", "--pid", "--vllm-log") if int(slots) else ())]
    if words[0] == "bash":
        text = (ROOT / words[1]).read_text()
    else:
        text = subprocess.run([sys.executable, *words[1:], "--help"], cwd=ROOT, capture_output=True, text=True, timeout=60).stdout
    assert [option for option in wanted if option not in text] == []


def test_our_own_server_may_take_a_little_more_memory_once(dgx):
    home, run = dgx
    (home / "one").write_text('echo 174146 > "$HOME/used"; sleep 1; echo "{}" > "$out/result.json"\n')  # 616 MiB more than when it was ready
    ran, out = run()
    assert ran.count("one http://127.0.0.1:8000 15324") == 1 and "someone else" not in out, out
    (home / "sweeps/holiday-one/result.json").unlink()
    (home / "one").write_text('echo 174146 > "$HOME/used"; sleep 1; echo 174762 > "$HOME/used"; sleep 1; echo "{}" > "$out/result.json"\n')
    assert "someone else came" in run()[1]


def test_one_empty_answer_of_nvidia_smi_is_not_a_visitor(dgx):
    home, run = dgx
    smi = home / "bin/nvidia-smi"
    smi.write_text(smi.read_text().replace("else cat", 'elif [[ -e $HOME/blink ]]; then rm "$HOME/blink"; else cat'))
    (home / "one").write_text('touch "$HOME/blink"; sleep 1; echo "{}" > "$out/result.json"\n')
    ran, out = run()
    assert "someone else" not in out and "one: measured" in out and not (home / "blink").exists(), out


def test_an_approved_version_goes_on_without_internet_and_another_one_does_not(dgx):
    home, run = dgx
    git = home / "bin/git"
    git.write_text(git.read_text().replace('case "$*" in', 'if [[ $* == ls-remote* ]]; then exit 128; fi; case "$*" in', 1))
    assert run(seconds=2)[0] == []
    (home / "holiday.approved").write_text("b" * 40 + "\n")
    assert run(seconds=2)[0] == []
    (home / "holiday.approved").write_text("a" * 40 + "\n")
    ran, out = run()
    assert len(ran) == 2 and "no answer from GitHub" in out


@pytest.fixture
def outage(tmp_path):
    """The parts of the package and security checks, with stand-ins for the checks themselves."""
    for folder in ("clone/scripts", "clone/security", "sec2"):
        (tmp_path / folder).mkdir(parents=True)
    shutil.copy(ROOT / "scripts/after_outage.sh", tmp_path / "clone/scripts")
    (tmp_path / "sec2/run.py").write_text("import sys, pathlib\nout = pathlib.Path(sys.argv[2]); out.mkdir()\n(out / 'security.json').write_text('{\"passed\": false}')\nsys.exit(1)\n")

    def run(part, check="echo RESULT: PASS"):
        (tmp_path / "clone/security/dgx_check.sh").write_text(f'mkdir "$1"; echo "HF ${{HF_HOME:-none}}"; {check}\n')
        env = {k: v for k, v in os.environ.items() if k != "HF_HOME"}
        subprocess.run(["bash", "clone/scripts/after_outage.sh", part, "--out", tmp_path / part, "--resume"], cwd=tmp_path,
                       env={**env, "HOME": str(tmp_path)}, capture_output=True, timeout=30)
        result = tmp_path / part / "result.json"
        return result.read_text() if result.exists() else None
    return run


def test_the_checks_after_the_outage_leave_a_result_only_if_they_said_something(outage):
    assert '"passed": false' in outage("security")
    assert "HF /nonexistent" in outage("packages", "echo RESULT: FAIL")
    assert "HF none" in outage("models")


@pytest.mark.parametrize("check", ["echo 'Temporary failure in name resolution' > $1/a.txt; echo RESULT: FAIL", "echo cut off"])
def test_without_internet_or_an_end_there_is_no_result(outage, check):
    assert outage("packages", check) is None


def test_tests_may_open_many_files(dgx):
    """With 1,024 both F3 tests lost requests on the DGX."""
    home, run = dgx
    (home / "one").write_text('ulimit -n > "$HOME/files"\necho "{}" > "$out/result.json"\n')
    run()
    assert int((home / "files").read_text()) >= 4096
