"""What the build may pull in: pinned actions, images by digest, packages by hash."""
from pathlib import Path
import re

import yaml

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = [ROOT / "monitoring/demo/compose.yml", ROOT / "monitoring/deploy/compose.yml"]
DIGEST = re.compile(r"^[\w./-]+:[\w.-]+@sha256:[0-9a-f]{64}$")


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


def test_every_action_is_pinned_to_a_commit():
    for path in (ROOT / ".github/workflows").glob("*.yml"):
        for used in re.findall(r"uses:\s*(.+)", path.read_text(encoding="utf-8")):
            assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40} # v[\d.]+", used.strip()), f"{path.name}: {used}"


def test_every_workflow_reads_the_repository_only():
    for path in (ROOT / ".github/workflows").glob("*.yml"):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert workflow["permissions"] == {"contents": "read"}, path.name
        for name, job in workflow["jobs"].items():
            assert "permissions" not in job, name
            assert job.get("timeout-minutes", 999) <= 120, f"{path.name}: {name} can run for six hours"


def test_third_party_images_are_pinned_by_digest():
    images = [service["image"] for path in COMPOSE
              for service in yaml.safe_load(path.read_text(encoding="utf-8"))["services"].values() if "image" in service]
    images += re.findall(r"^FROM (?!\$)(\S+)", read("monitoring/demo/Dockerfile"), re.M)
    assert len(images) == 9
    for image in images:
        assert DIGEST.match(image), image
    # The smoke test's mock reuses the base image instead of pulling a floating tag.
    assert "python:3.12-slim \\" not in read("monitoring/deploy/smoke.sh")


def test_every_compose_service_drops_capabilities_and_new_privileges():
    for path in COMPOSE:
        for name, service in yaml.safe_load(path.read_text(encoding="utf-8"))["services"].items():
            assert service.get("cap_drop") == ["ALL"], name
            assert service.get("security_opt") == ["no-new-privileges:true"], name
            assert service.get("read_only") is True, name
            assert not service.get("cap_add") and not service.get("privileged"), name


def test_the_image_installs_only_hash_locked_wheels():
    installs = re.findall(r"pip install (.*)", read("monitoring/demo/Dockerfile").replace("\\\n", " "))
    assert installs
    for arguments in installs:
        assert "--require-hashes" in arguments and "--only-binary :all:" in arguments
    lock = read("monitoring/demo/requirements.txt").replace("\\\n", " ")
    locked = [line for line in lock.splitlines() if line and not line.startswith("#")]
    assert len(locked) > 20
    for line in locked:
        assert re.match(r"[\w.-]+==\S+ ", line) and "--hash=sha256:" in line, line


def test_the_image_runs_the_versions_the_dgx_runs():
    def pins(path):
        found = re.findall(r"^([\w.-]+)==([^\s;]+)", read(path), re.M)
        return {name.lower().replace("_", "-"): version for name, version in found}
    image, ops = pins("monitoring/demo/requirements.txt"), pins("requirements-ops.txt")
    shared = image.keys() & ops.keys()
    assert {"aiohttp", "pyjwt", "cryptography", "numpy", "scipy", "pandas", "pydantic", "pyyaml"} <= shared
    assert {name: image[name] for name in shared} == {name: ops[name] for name in shared}


def test_downloaded_binaries_are_checked_against_hashes_kept_here():
    script = read("monitoring/install_prometheus.sh")
    assert "sha256sums.txt" not in script  # A hash fetched next to the file proves nothing about who made it.
    assert len(set(re.findall(r"\b[0-9a-f]{64}\b", script))) == 6


def test_cluster_image_takes_only_named_source_folders():
    rules = [line for line in read("deploy/k8s/Dockerfile.dockerignore").splitlines() if line and not line.startswith("#")]
    # Everything else, such as an untracked key file in the checkout, stays out of the image.
    assert rules[0] == "*" and rules[-1] == "**/__pycache__"
    named = {rule[1:] for rule in rules[1:-1]}
    assert named == {"audit", "b200", "configs", "console", "gateway", "scripts", "stress", "twin", "twinloop", "twinpipe"}
    assert all((ROOT / name).is_dir() for name in named)
