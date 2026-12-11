from pathlib import Path
import subprocess

import pytest

from b200.publish_results import FILE_LIMIT, LOG_FILE_LIMIT, TOTAL_LIMIT, publish
from b200.queue_notifications import Notifications, send_heartbeat


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, text=True, capture_output=True, check=True).stdout.strip()


@pytest.fixture
def repositories(tmp_path, monkeypatch):
    config = tmp_path / "test-gitconfig"
    config.touch()
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    repo = tmp_path / "repo"
    repo.mkdir()
    remote = tmp_path / "remote.git"
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "Test Publisher")
    git(repo, "config", "user.email", "test@example.invalid")
    # A preexisting results branch may have inherited this rule from main.
    (repo / ".gitignore").write_text("results/\n", encoding="utf-8")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-m", "main fixture")
    git(repo, "init", "--bare", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    return repo, remote


def test_only_small_allowed_results_are_added_to_results_worktree(repositories, tmp_path, capsys):
    repo, remote = repositories
    main = git(repo, "rev-parse", "main")
    git(repo, "push", "origin", "main:results")
    out = tmp_path / "night"
    out.mkdir()
    (out / "STATUS.md").write_text("Running\n", encoding="utf-8")
    (out / "queue_manifest.json").write_text("{}", encoding="utf-8")
    (out / "queue.log").write_text("Queue Git commit: fixture", encoding="utf-8")
    (out / "too-large.log").write_bytes(b"x" * LOG_FILE_LIMIT)
    (out / "points_too_large.csv").write_bytes(b"x" * FILE_LIMIT)
    for index in range(6):
        (out / f"points_{index}.csv").write_bytes(b"x" * 900_000)
    arm = out / "nested"
    arm.mkdir()
    (arm / "gpu_monitor.log").write_bytes(b"x" * (FILE_LIMIT + 1))
    (arm / "sample summary_summary.json").write_text("{}", encoding="utf-8")

    assert publish(out, repo, job="sweep", status="completed")
    output = capsys.readouterr().out
    assert "file size limit" in output and "total size limit" in output
    assert git(repo, "rev-parse", "main") == main
    assert git(repo, "branch", "--show-current") == "main"
    assert not (repo / "results").exists()
    entries = git(remote, "ls-tree", "-rl", "results", "results/night").splitlines()
    paths = [entry.split("\t", 1)[1] for entry in entries]
    sizes = [int(entry.split("\t", 1)[0].split()[-1]) for entry in entries]
    assert set(paths) == {"results/night/STATUS.md", "results/night/queue_manifest.json",
                          "results/night/nested/sample summary_summary.json",
                          "results/night/queue.log", "results/night/nested/gpu_monitor.log",
                          *(f"results/night/points_{index}.csv" for index in range(5))}
    assert max(sizes) < LOG_FILE_LIMIT
    assert sum(size for path, size in zip(paths, sizes) if not path.endswith(".log")) < TOTAL_LIMIT
    assert git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", "results").splitlines() == sorted(paths)
    assert git(remote, "log", "-1", "--format=%s", "results").startswith("results: sweep completed ")


def test_running_status_does_not_republish_logs_or_points(repositories, tmp_path):
    repo, remote = repositories
    out = tmp_path / "night"
    out.mkdir()
    (out / "STATUS.md").write_text("Active step", encoding="utf-8")
    (out / "queue_manifest.json").write_text('{"current": {}}', encoding="utf-8")
    (out / "queue.log").write_text("new log", encoding="utf-8")
    (out / "points_fixture.csv").write_text("new points", encoding="utf-8")

    assert publish(out, repo, job="sweep", status="running", status_only=True)
    assert git(remote, "ls-tree", "-r", "--name-only", "results").splitlines() == [
        "results/night/STATUS.md", "results/night/queue_manifest.json",
    ]
    assert git(remote, "show", "results:results/night/STATUS.md") == "Active step"


def test_push_failure_keeps_commit_and_redacts_git_output(repositories, tmp_path, capsys):
    repo, remote = repositories
    secret = "synthetic-credential-NEVER-PRINT"
    out = tmp_path / "night"
    out.mkdir()
    # This is a dummy fixture, never the user's credentials file.
    dummy_credentials = out / ".git-credentials"
    dummy_credentials.write_text(f"https://tester:{secret}@example.invalid\n", encoding="utf-8")
    (out / "STATUS.md").write_text("waiting\n", encoding="utf-8")
    hook = remote / "hooks" / "pre-receive"
    hook.write_bytes(f"#!/bin/sh\nprintf '%s\\n' '{secret}' >&2\nexit 1\n".encode())
    hook.chmod(0o755)

    assert not publish(out, repo)
    result = capsys.readouterr()
    assert result.err.count("publish failed:") == 1
    assert secret not in result.out + result.err
    assert ".git-credentials" not in git(repo, "ls-tree", "-r", "--name-only", "results")
    commit = git(repo, "rev-parse", "results")
    assert git(repo, "show", "results:results/night/STATUS.md") == "waiting"
    assert git(repo, "branch", "--show-current") == "main"

    hook.write_bytes(b"#!/bin/sh\nexit 0\n")
    assert publish(out, repo)
    assert git(remote, "rev-parse", "results") == commit


def test_heartbeat_secrets_travel_through_stdin_only(monkeypatch):
    url = "https://health.invalid/dummy-secret"
    calls = []
    monkeypatch.setenv("OPS_HC_URL", url)
    monkeypatch.setattr("b200.queue_notifications.subprocess.run", lambda args, **kw: calls.append((args, kw)))
    send_heartbeat(url)
    send_heartbeat(url, failed=True)
    for args, opts in calls:
        assert "10" in args and "dummy-secret" not in " ".join(args)
        assert "OPS_HC_URL" not in opts["env"]
        assert opts["stdout"] == opts["stderr"] == subprocess.DEVNULL
    assert calls[0][1]["input"] == f'url = "{url}"\n'
    assert calls[1][1]["input"] == f'url = "{url}/fail"\n'


def test_publication_intervals_job_completion_and_disable(tmp_path, monkeypatch):
    from b200 import queue_notifications

    now = 0
    calls = []
    class Inline:
        def __init__(self, **_):
            pass

        def submit(self, function, *args, **kwargs):
            function(*args, **kwargs)

        def shutdown(self):
            pass

    monkeypatch.setattr(queue_notifications, "monotonic", lambda: now)
    monkeypatch.setattr(queue_notifications, "ThreadPoolExecutor", Inline)
    monkeypatch.setattr(queue_notifications, "publish", lambda *args, **kw: calls.append(("publish", kw)))
    monkeypatch.setattr(queue_notifications, "send_heartbeat", lambda url, failed=False: calls.append(("ping", failed)))
    monkeypatch.setenv("OPS_HC_URL", "https://health.invalid/dummy")
    monkeypatch.setenv("OPS_PUBLISH", "1")
    current = {"job": "sweep"}
    with Notifications(tmp_path) as notes:
        now = 59
        notes.tick(current)
        assert calls == []
        now = 60
        notes.tick(current)
        assert calls == [("publish", {"job": "sweep", "status": "running", "status_only": True})]
        now = 300
        notes.tick(current)
        assert ("ping", False) in calls
        now = 899
        notes.tick(current)
        assert ("publish", {"job": "sweep", "status": "running"}) not in calls
        now = 900
        notes.tick(current)
        notes.job_finished("sweep", "failed")
    assert calls[-4:] == [("publish", {"job": "sweep", "status": "running"}),
                          ("publish", {"job": "sweep", "status": "failed"}), ("ping", True), ("ping", False)]

    calls.clear()
    monkeypatch.setenv("OPS_PUBLISH", "0")
    with Notifications(tmp_path) as notes:
        now += 60
        notes.tick(current)
        notes.job_finished("sweep", "completed")
    assert calls == [("ping", False)]
