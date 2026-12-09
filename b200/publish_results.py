"""Publish bounded queue artifacts through an isolated results worktree."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import NamedTemporaryFile


from b200.git_remote import remote_name, verify_remote


ROOT = Path(__file__).resolve().parents[1]
FILE_LIMIT = 1_000_000
TOTAL_LIMIT = 5_000_000
LOG_FILE_LIMIT = 5_000_000
LOG_TOTAL_LIMIT = 20_000_000
JOBS = {"sweep", "gateway", "crosscheck", "repeats", "openloop", "gateway-controls"}
STATUSES = {"pending", "running", "completed", "failed", "skipped", "interrupted"}


class PublishError(RuntimeError):
    pass


def git(cwd, *args, reason="Git operation failed", stdin=None, accepted=(0,)):
    # Git handles configured authentication. Neither its diagnostics nor tracing
    # are exposed, since remotes and credential helpers can emit secrets.
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("GIT_TRACE", "GCM_TRACE"))
           and key not in ("GIT_CURL_VERBOSE", "OPS_HC_URL", "GIT_DIR", "GIT_WORK_TREE",
                           "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_NAMESPACE")}
    env.update(GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never")
    try:
        result = subprocess.run(["git", *args], cwd=cwd, env=env, input=stdin,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                text=True, timeout=20)
    except subprocess.TimeoutExpired:
        raise PublishError(f"{reason}: timed out") from None
    except OSError:
        raise PublishError(f"{reason}: git unavailable") from None
    if result.returncode not in accepted:
        raise PublishError(f"{reason}: git exited {result.returncode}")
    return result


@contextmanager
def publisher_lock(path):
    with path.open("a+b") as file:
        if os.name == "nt":
            import msvcrt

            if file.tell() == 0:
                file.write(b"\0")
                file.flush()
            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def common_git_dir(repo):
    return (repo / git(repo, "rev-parse", "--git-common-dir").stdout.strip()).resolve()


def results_worktree(repo, common, name):
    worktree = common / "ops-results-worktree"
    if not worktree.exists():
        branch = git(repo, "show-ref", "--verify", "--quiet", "refs/heads/results", accepted=(0, 1))
        if branch.returncode == 0:
            git(repo, "worktree", "add", str(worktree), "results", reason="cannot create results worktree")
        else:
            remote = git(repo, "ls-remote", "--exit-code", name, "refs/heads/results",
                         reason="cannot check remote results branch (network or configured credentials)",
                         accepted=(0, 2))
            if remote.returncode == 0:
                git(repo, "fetch", "--no-tags", "--refmap=", name, "refs/heads/results",
                    reason="cannot fetch results branch (network or configured credentials)")
                start = "FETCH_HEAD"
            else:
                tree = git(repo, "hash-object", "-w", "-t", "tree", "--stdin", stdin="").stdout.strip()
                start = git(repo, "commit-tree", tree, "-m", "Initialize results branch",
                            reason="cannot initialize results branch").stdout.strip()
            git(repo, "worktree", "add", "-b", "results", str(worktree), start,
                reason="cannot create results worktree")
    if (common_git_dir(worktree) != common
            or git(worktree, "symbolic-ref", "--short", "HEAD").stdout.strip() != "results"):
        raise PublishError("publication worktree is not on results")
    if git(worktree, "status", "--porcelain").stdout.strip():
        raise PublishError("results worktree has pending changes")
    return worktree


def regular_files(root):
    for directory, dirs, files in os.walk(root, followlinks=False):
        parent = Path(directory)
        dirs[:] = sorted(name for name in dirs if not name.startswith(".") and not (parent / name).is_symlink())
        for name in sorted(files):
            path = parent / name
            if not path.is_symlink() and path.is_file():
                yield path


def candidates(out):
    for name in ("STATUS.md", "queue_manifest.json"):
        path = out / name
        if not path.is_symlink() and path.is_file():
            yield path
    for path in regular_files(out):
        if (path.suffix == ".log" or path.name in {"acceptance.json", "controls.json"}
                or path.name.endswith("_summary.json")
                or (path.name.startswith("points_") and path.suffix == ".csv")):
            yield path


def safe_directory(root, relative):
    for part in relative.parts:
        root = root / part
        if root.is_symlink():
            raise PublishError("symbolic link in results destination")
        root.mkdir(exist_ok=True)
    return root


def copy_results(out, worktree):
    target = safe_directory(worktree, Path("results") / out.name)
    totals = {False: 0, True: 0}
    for path in regular_files(target):
        totals[path.suffix == ".log"] += path.stat().st_size
    copied = []
    for path in candidates(out):
        relative = path.relative_to(out)
        is_log = path.suffix == ".log"
        file_limit = LOG_FILE_LIMIT if is_log else FILE_LIMIT
        total_limit = LOG_TOTAL_LIMIT if is_log else TOTAL_LIMIT
        if path.stat().st_size >= file_limit:
            print(f"publish skipped: {relative} (file size limit)")
            continue
        with path.open("rb") as file:
            data = file.read(file_limit)
        if len(data) >= file_limit:
            print(f"publish skipped: {relative} (file size limit)")
            continue
        destination = safe_directory(target, relative.parent) / relative.name
        if destination.is_symlink():
            raise PublishError("symbolic link in results destination")
        previous = destination.stat().st_size if destination.exists() else 0
        updated = totals[is_log] - previous + len(data)
        if updated >= total_limit:
            print(f"publish skipped: {relative} (total size limit)")
            continue
        with NamedTemporaryFile(dir=destination.parent, delete=False) as scratch:
            scratch.write(data)
        Path(scratch.name).replace(destination)
        totals[is_log] = updated
        copied.append(destination.relative_to(worktree).as_posix())
    if copied:
        git(worktree, "--literal-pathspecs", "add", "-f", "--pathspec-from-file=-",
            "--pathspec-file-nul", stdin="\0".join(copied) + "\0", reason="cannot stage results")
    return git(worktree, "diff", "--cached", "--quiet", accepted=(0, 1)).returncode == 1


def commit_subject(out, job=None, status=None):
    if not job or not status:
        manifest_path = out / "queue_manifest.json"
        if not manifest_path.is_symlink() and manifest_path.is_file() and manifest_path.stat().st_size < FILE_LIMIT:
            try:
                data = json.loads(manifest_path.read_text(encoding="utf-8"))
                job = job or data.get("current", {}).get("job")
                status = status or data.get("jobs", {}).get(job, {}).get("status")
            except (ValueError, AttributeError, TypeError, OSError):
                pass
    job = job if isinstance(job, str) and job in JOBS else "queue"
    status = status if isinstance(status, str) and status in STATUSES else "snapshot"
    utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return f"results: {job} {status} {utc}"


def publish(out, repo=ROOT, *, job=None, status=None):
    try:
        out = Path(out).resolve(strict=True)
        if not out.is_dir() or not out.name:
            raise PublishError("OUT_DIR must be a named directory")
        repo = Path(repo).resolve()
        name = remote_name()
        verify_remote(lambda *args: git(repo, *args, reason="cannot inspect the selected remote").stdout.strip(), name)
        common = common_git_dir(repo)
        with publisher_lock(common / "ops-results-publish.lock"):
            worktree = results_worktree(repo, common, name)
            verify_remote(
                lambda *args: git(worktree, *args, reason="cannot verify results worktree remote").stdout.strip(), name)
            if copy_results(out, worktree):
                git(worktree, "commit", "-m", commit_subject(out, job, status), reason="cannot commit results")
            git(worktree, "push", name, "refs/heads/results:refs/heads/results",
                reason="push rejected or unavailable (check network or configured credentials)")
        return True
    except (PublishError, ValueError) as exc:
        print(f"publish failed: {exc}", file=sys.stderr)
    except OSError:
        print("publish failed: results files unavailable or publisher already running", file=sys.stderr)
    except Exception:
        print("publish failed: unexpected publisher error", file=sys.stderr)
    return False


if __name__ == "__main__":
    if len(sys.argv) == 2:
        publish(sys.argv[1])
    else:
        print("publish failed: expected OUT_DIR", file=sys.stderr)
