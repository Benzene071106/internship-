"""Show that each security check can fail: plant one known fault for it, and expect the check to find exactly that.

Usage: python security/drill.py packages | secrets GITLEAKS | images
packages needs pip-audit and network, secrets the gitleaks binary and git, images Docker. Nothing planted is installed or kept.
"""
from pathlib import Path
from secrets import token_urlsafe
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
# End of life since 2026, so it will never lose this finding. The demo used it until 2026-12-24.
OLD_IMAGE = "grafana/promtail:3.6.11@sha256:a761cb834cfaeee29745440d4884d6748f0a08d8f68928db1d707018c1dcfbe9"
OLD = "aiohttp==3.13.3"  # The demo image ran this version until 2026-12-22; pip-audit knows its advisories.


def expect(name, command, code, text, **options):
    done = subprocess.run([str(part) for part in command], capture_output=True, text=True, encoding="utf-8", errors="replace", **options)
    output = done.stdout + done.stderr
    good = done.returncode == code and text.lower() in output.lower()
    print(f"{'PASS' if good else 'FAIL'} {name} (exit {done.returncode}, expected {code})")
    if not good:
        print(output[-2000:])
    return good


def packages(folder):
    gate = [sys.executable, ROOT / "security/pip_audit_gate.py", "--no-deps", "--disable-pip", "-r"]
    (folder / "old.txt").write_text(OLD + "\n", encoding="utf-8")
    (folder / "changed.txt").write_text(f"{OLD} --hash=sha256:{'0' * 64}\n", encoding="utf-8")
    return [
        expect("clean: the DGX lock passes", [*gate, ROOT / "requirements-ops.lock"], 0, "no known vulnerabilities found"),
        expect("planted: a package with known vulnerabilities", [*gate, folder / "old.txt"], 1, "aiohttp"),
        expect("planted: a package file whose content was changed", [
            sys.executable, "-m", "pip", "download", "--no-deps", "--require-hashes", "--only-binary", ":all:", "--no-cache-dir",
            "-d", folder, "-r", folder / "changed.txt"], 1, "do not match the hashes"),
    ]


def secrets(folder, gitleaks):
    def scan(kind):
        return [Path(gitleaks).resolve(), kind, "--config", ROOT / "security/gitleaks.toml", "--redact", "--no-banner", "--verbose", repo]

    def git(*arguments):
        subprocess.run(["git", "-C", repo, "-c", "user.name=drill", "-c", "user.email=drill@localhost", "-c", "commit.gpgsign=false",
                        *arguments], check=True, capture_output=True)
    repo = folder / "repo"
    repo.mkdir()
    git("init", "-q")
    note = repo / "note.txt"
    note.write_text("nothing secret\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "clean")
    results = [expect("clean: a repository without a key", scan("git"), 0, "no leaks found")]
    note.write_text(f"Authorization: Bearer {token_urlsafe(32)}\n", encoding="utf-8")
    results.append(expect("planted: a Gateway key in a file", scan("dir"), 1, "ops-bearer-key"))
    git("commit", "-qam", "leak")
    note.write_text("removed again\n", encoding="utf-8")
    git("commit", "-qam", "hide it")
    return results + [expect("planted: a key that a later commit removed", scan("git"), 1, "ops-bearer-key")]


def images(folder):
    from scan_images import CACHE, TRIVY
    (folder / "Dockerfile").write_text("FROM scratch\nUSER root\nEXPOSE 22\n", encoding="utf-8")
    folder.chmod(0o755)
    trivy = ["docker", "run", "--rm", "-v", "/var/run/docker.sock:/var/run/docker.sock", "-v", f"{CACHE}:/root/.cache",
             "-v", f"{folder}:/planted:ro", TRIVY]
    return [
        expect("planted: an image with a known critical vulnerability", [
            *trivy, "image", "--quiet", "--scanners", "vuln", "--severity", "CRITICAL", "--ignore-unfixed", "--exit-code", "1", OLD_IMAGE],
            1, "CVE-2026-37236"),
        expect("planted: a container that runs as root", [
            *trivy, "config", "--quiet", "--severity", "HIGH,CRITICAL", "--exit-code", "1", "/planted"], 1, "root"),
    ]


def main(arguments):
    drills = {"packages": (packages, 0), "secrets": (secrets, 1), "images": (images, 0)}
    if not arguments or arguments[0] not in drills or len(arguments) != 1 + drills[arguments[0]][1]:
        sys.exit(__doc__)
    with tempfile.TemporaryDirectory() as folder:
        results = drills[arguments[0]][0](Path(folder), *arguments[1:])
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
