"""Scan our image, every third-party image in the Compose and Kubernetes files, and the deployment files with trivy. Needs Docker.

Usage: python security/scan_images.py IMAGE [--write-sbom]
IMAGE is a local build of deploy/k8s/Dockerfile. Fails on a CRITICAL vulnerability that has a fix, on a HIGH or CRITICAL
misconfiguration, and when the packages in IMAGE differ from security/sbom.cdx.json. --write-sbom updates that file.
"""
import json
from pathlib import Path
import re
import subprocess
import sys

import yaml

ROOT = Path(__file__).resolve().parents[1]
SBOM = ROOT / "security/sbom.cdx.json"
COMPOSE = ("monitoring/demo/compose.yml", "monitoring/deploy/compose.yml")
TRIVY = "aquasec/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36"
CACHE = "ops-trivy-cache"


def third_party_images():
    services = [service for path in COMPOSE for service in yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))["services"].values()]
    images = {service["image"] for service in services if "image" in service}
    for path in (ROOT / "deploy/k8s").rglob("*.yaml"):
        images |= set(re.findall(r"image: (\S+@sha256:\w+)", path.read_text(encoding="utf-8")))
    return sorted(images)


def trivy(*arguments, **options):
    # The Docker socket gives this container full control of the host, so its image is pinned by digest.
    return subprocess.run(["docker", "run", "--rm", "-v", "/var/run/docker.sock:/var/run/docker.sock", "-v", f"{CACHE}:/root/.cache",
                           "-v", f"{ROOT}:/repo:ro", "-w", "/repo", TRIVY, *arguments, "--quiet", "--skip-version-check"], **options)


def bill_of_materials(report):
    """The packages of a trivy CycloneDX report, without its timestamps and random ids, so that two scans compare equal."""
    components = [{key: item[key] for key in ("type", "name", "version", "purl", "licenses") if key in item} for item in report["components"]]
    return {"bomFormat": report["bomFormat"], "specVersion": report["specVersion"], "version": 1,
            "components": sorted(components, key=lambda item: (item.get("purl", ""), item["name"], item.get("version", "")))}


def changes(old, new):
    before, after = ({item.get("purl") or f"{item['name']}@{item.get('version')}" for item in bom["components"]} for bom in (old, new))
    return [f"- {name}" for name in sorted(before - after)] + [f"+ {name}" for name in sorted(after - before)]


def main(image, write=False):
    failed = []
    for name in [image, *third_party_images()]:
        print(f"== {name}", flush=True)
        if name != image:
            subprocess.run(["docker", "pull", "--quiet", name], check=True)
        if trivy("image", "--scanners", "vuln", "--severity", "CRITICAL", "--ignore-unfixed", "--exit-code", "1",
                 "--ignorefile", "security/trivyignore.yaml", name).returncode:
            failed.append(name)
    print("== deployment files", flush=True)
    if trivy("config", "--severity", "HIGH,CRITICAL", "--exit-code", "1", ".").returncode:
        failed.append("deployment files")
    report = trivy("image", "--format", "cyclonedx", image, check=True, capture_output=True, text=True).stdout
    found = bill_of_materials(json.loads(report))
    if write:
        SBOM.write_text(json.dumps(found, indent=1) + "\n", encoding="utf-8", newline="\n")
    elif drift := changes(json.loads(SBOM.read_text(encoding="utf-8")), found):
        print("The image no longer matches security/sbom.cdx.json. Review this, then run with --write-sbom:", *drift, sep="\n")
        failed.append("bill of materials")
    print("FAIL " + ", ".join(failed) if failed else "PASS")
    return bool(failed)


if __name__ == "__main__":
    names = [argument for argument in sys.argv[1:] if argument != "--write-sbom"]
    if len(names) != 1:
        sys.exit(__doc__)
    sys.exit(main(names[0], "--write-sbom" in sys.argv[1:]))
