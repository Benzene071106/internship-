"""What the build may pull in: pinned actions, images by digest, packages by hash."""
from datetime import date, timedelta
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("scan_images", ROOT / "security/scan_images.py")
scan = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(scan)
COMPOSE = [ROOT / "monitoring/demo/compose.yml", ROOT / "monitoring/deploy/compose.yml"]
DIGEST = re.compile(r"^[\w./-]+:[\w.-]+@sha256:[0-9a-f]{64}$")


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


def pins(path):
    found = re.findall(r"^([\w.-]+)==([^\s;]+)", read(path), re.M)
    return {name.lower().replace("_", "-"): version for name, version in found}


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
            # One deliberate exception: the soak with a fake model lasts 5 hours, and only a change of its list of runs starts it.
            longest = 350 if path.name == "incident_soak.yml" else 120
            assert job.get("timeout-minutes", 999) <= longest, f"{path.name}: {name} can run for six hours"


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
            assert re.fullmatch(r"[1-9]\d*:[1-9]\d*", service.get("user", "")), f"{name} could run as root"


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


def test_the_dgx_lock_has_every_ops_package_with_hashes():
    lock, ops = pins("requirements-ops.lock"), pins("requirements-ops.txt")
    assert {name: lock.get(name) for name in ops} == ops and len(lock) > len(ops)
    blocks = read("requirements-ops.lock").replace("\\\n", " ").splitlines()[1:]
    assert len(blocks) == len(lock) and all("--hash=sha256:" in line for line in blocks)


def test_nothing_here_opens_images_with_pillow():
    # The reason why CVE-2026-137940 (a crash in ImageMath) is accepted.
    for path in ROOT.rglob("*.py"):
        if not {".git", "tests", "node_modules"} & set(path.relative_to(ROOT).parts):
            text = path.read_text(encoding="utf-8")
            assert not re.search(r"^\s*(from|import) PIL\b|ImageMath", text, re.M), path


def test_the_image_runs_the_versions_the_dgx_runs():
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
    assert named == {"audit", "b200", "configs", "console", "enginesim", "gateway", "incidents", "monitoring/render_rules.py",
                     "monitoring/rules", "scripts", "stress", "twin", "twinloop", "twinpipe"}
    assert all((ROOT / name).exists() for name in named)


def test_kubernetes_uses_the_scanned_images():
    images = set(re.findall(r"image: (\S+)", "".join(path.read_text(encoding="utf-8") for path in (ROOT / "deploy/k8s").rglob("*.yaml"))))
    assert {image for image in images if not image.startswith("ops-")} == {
        image for image in scan.third_party_images() if image.startswith(("prom/prometheus:", "prom/alertmanager:"))}


def test_every_third_party_image_is_scanned():
    assert scan.third_party_images() == sorted({service["image"] for path in COMPOSE for service in yaml.safe_load(
        path.read_text(encoding="utf-8"))["services"].values() if "image" in service})
    assert DIGEST.match(scan.TRIVY)


def test_bill_of_materials_is_stable_and_shows_changes():
    def report(version, stamp):
        return {"bomFormat": "CycloneDX", "specVersion": "1.7", "serialNumber": stamp, "metadata": {"timestamp": stamp}, "components": [
            {"bom-ref": stamp, "type": "library", "name": "b", "version": version, "purl": f"pkg:pypi/b@{version}", "properties": [{"name": stamp}]},
            {"bom-ref": stamp, "type": "library", "name": "a", "version": "1", "purl": "pkg:pypi/a@1",
             "licenses": [{"license": {"name": "MIT"}}]}]}
    old = scan.bill_of_materials(report("1", "x"))
    assert old == scan.bill_of_materials(report("1", "y"))
    assert [item["name"] for item in old["components"]] == ["a", "b"] and old["components"][0]["licenses"]
    new = scan.bill_of_materials(report("2", "x"))
    assert scan.changes(old, old) == [] and scan.changes(old, new) == ["- pkg:pypi/b@1", "+ pkg:pypi/b@2"]


def test_the_vllm_lock_has_the_new_server_and_everything_our_jobs_import():
    lock = pins("requirements-vllm.lock")
    assert lock["vllm"] == "0.35.0" and {"torch", "transformers", "pip", "zstandard", *pins("requirements-ops.txt")} <= lock.keys()
    blocks = read("requirements-vllm.lock").replace("\\\n", " ").splitlines()[1:]
    assert len(blocks) == len(lock) and all("--hash=sha256:" in line for line in blocks)


@pytest.mark.skipif(os.name == "nt", reason="needs bash")
@pytest.mark.parametrize("waiting, exists, reason", [(True, False, "running or waiting"), (False, True, "exists already")])
def test_the_vllm_upgrade_refuses_to_disturb_what_is_there(tmp_path, waiting, exists, reason):
    for name, code in (("pgrep", 0 if waiting else 1), ("nvidia-smi", 0), ("python3", 0)):
        (tmp_path / name).write_text(f'#!/bin/sh\necho "{name}" >> "{tmp_path}/calls"\nexit {code}\n', encoding="utf-8")
        (tmp_path / name).chmod(0o755)
    new = tmp_path / "new"
    if exists:
        new.mkdir()
    done = subprocess.run(["bash", str(ROOT / "security/vllm_upgrade.sh"), str(new)], capture_output=True, text=True, timeout=30,
                          env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"})
    calls = (tmp_path / "calls").read_text(encoding="utf-8") if (tmp_path / "calls").exists() else ""
    assert done.returncode == 1 and reason in done.stderr and "python3" not in calls
    assert new.exists() == exists


def test_checked_in_bill_of_materials_matches_the_lock():
    listed = {item["purl"] for item in json.loads(read("security/sbom.cdx.json"))["components"] if item.get("purl", "").startswith("pkg:pypi/")}
    locked = {f"pkg:pypi/{name}@{version}" for name, version in re.findall(r"^([\w.-]+)==([^\s;]+)", read("monitoring/demo/requirements.txt"), re.M)}
    assert listed == locked


def test_accepted_image_risks_expire_and_name_one_file():
    entries = yaml.safe_load(read("security/trivyignore.yaml"))["vulnerabilities"]
    assert isinstance(entries, list)
    for entry in entries:
        assert entry["statement"] and entry["paths"] and entry["expired_at"] <= date.today() + timedelta(days=90)


def test_secrets_page_lists_every_secret_the_code_reads():
    page, names = read("docs/secrets.md"), set()
    for folder in ("audit", "gateway", "console", "incidents", "monitoring", "replay", "scripts", "b200"):
        for path in (ROOT / folder).rglob("*"):
            if path.suffix in {".py", ".sh", ".yml"} and path.is_file():
                text = path.read_text(encoding="utf-8")
                names |= set(re.findall(r"""read_secret\(["'](\w+)""", text))
                names |= set(re.findall(r"\b(\w*(?:KEYS_FILE|OIDC_FILE|READ_TOKEN)|OPS_DEPLOY_\w+_DIR)\b", text))
    assert len(names) >= 8
    assert {name for name in names if f"`{name}`" not in page} == set()
