# Supply chain

What the build may pull in, and the checks that watch it. Three jobs in [`ci.yml`](../.github/workflows/ci.yml) run on every pull request, on every push to main, and every Monday, because new vulnerabilities appear without a change here. Accepted risks live in [`security/`](../security/) and expire.

## What is pinned

| Input | Pinned by | Where |
|---|---|---|
| GitHub Actions | Commit | `.github/workflows` |
| Container images | Digest | Compose files, `monitoring/demo/Dockerfile`, `security/scan_images.py` |
| Python packages in the container | Version and SHA-256, including indirect ones; wheels only | [`requirements.txt`](../monitoring/demo/requirements.txt), written by [`security/lock.py`](../security/lock.py) |
| Prometheus, Alertmanager, node_exporter | SHA-256 kept in this repository | [`install_prometheus.sh`](../monitoring/install_prometheus.sh) |
| Python packages on the DGX, without vLLM | Version and SHA-256, including indirect ones; wheels only. **The running environment was installed before this lock existed.** | [`requirements-ops.lock`](../requirements-ops.lock), also written by `security/lock.py`. The versions come from `requirements-ops.txt`. |

[`tests/test_supply_chain.py`](../tests/test_supply_chain.py) fails if an unpinned one is added. Nothing updates the pins by itself.

## What is checked

| Job | Tool | Fails when | Accepted risks |
|---|---|---|---|
| Dependency audit | `pip-audit` 2.10.1 | Any known vulnerability in the DGX versions, the container's locked packages, or the installed `ops`, `dev`, `online`, `stress` and `tracing` extras | [`pip_allow.yaml`](../security/pip_allow.yaml): id, reason and an expiry at most 90 days ahead ([`pip_audit_gate.py`](../security/pip_audit_gate.py)) |
| Image scan | `trivy` 0.77.0, from its own image | A CRITICAL vulnerability with a fix in our image or in any third-party image of the Compose files; a HIGH or CRITICAL misconfiguration in the Dockerfiles and manifests; a package that is not in the bill of materials ([`scan_images.py`](../security/scan_images.py)) | [`trivyignore.yaml`](../security/trivyignore.yaml): none at the moment. An entry needs a file, a reason and `expired_at` |
| Secret scan | `gitleaks` 8.30.1 (binary, SHA-256 checked) | A secret anywhere in the full Git history or the working tree | [`gitleaks.toml`](../security/gitleaks.toml): reviewed false positives only |

`gitleaks` has a custom rule, `ops-bearer-key`, for a literal Gateway or Console key (`Bearer <43+ characters>` or `OPS_..._KEY=<43+ characters>`). Only SHA-256 digests of keys belong in configuration.

**A check that never fails proves nothing.** So CI also runs [`security/drill.py`](../security/drill.py). It plants an old package, a package file with changed content, a key in a file, a key that a later commit removed, an image with a known critical vulnerability and a container that runs as root. Each must be caught. Nothing planted is installed or kept.

## Bill of materials (SBOM)

[`security/sbom.cdx.json`](../security/sbom.cdx.json) lists every Debian and Python package in the image that runs the Gateway and the Console, in CycloneDX format with licences. CI scans the built image and fails when the two differ, so a new package shows up as a line in the pull request. Timestamps and random ids are left out to make that comparison possible.

It covers this one image, built for x86. It does not cover the third-party images or the DGX environments.

## Model weights

The serving configuration names the model but no version of it, so a new download may bring different files. [`verify_model.py`](../security/verify_model.py) checks a downloaded copy. It only reads files, uses no GPU, and should take one to two minutes for a 32 GB model on a fast disk.

```bash
model=$(ls -d ~/hf/hub/models--Qwen--Qwen3-32B-FP8/snapshots/*)
python security/verify_model.py "$model" --hub --record ~/qwen3-32b-fp8.json   # once, needs network
python security/verify_model.py "$model" --check ~/qwen3-32b-fp8.json    # before serving
```

It fails on damaged, replaced, missing or added files, and on formats that can run code when loaded, such as pickle. `--hub` compares every file with the hashes that Hugging Face publishes for that commit, so the first record does not have to trust the disk. It has been tested on small made-up files, not yet on the DGX. To pin the version, start vLLM with `--revision <commit>`.

## On the DGX

[`security/dgx_check.sh`](../security/dgx_check.sh) answers what CI cannot: known vulnerabilities in the environment that really runs, vLLM included; whether the locked packages install there; and whether the model files are the published ones. It uses no GPU, waits until our queued GPU tests are done, and takes about 15 minutes.

```bash
source ~/venvs/ops/bin/activate
nohup setsid bash security/dgx_check.sh ~/security-check > ~/security-check.log 2>&1 < /dev/null &
```

It prints one PASS or FAIL line for each check. Expect a FAIL for `installed-packages` the first time: nobody has scanned vLLM's packages before.

## Update something

```bash
# A Python package: edit requirements-ops.txt or monitoring/demo/requirements.in, then
python3.12 security/lock.py

# An image: change the tag and the digest. This prints the digest.
docker buildx imagetools inspect <image>:<tag> --format '{{.Manifest.Digest}}'

# Scan everything and rewrite the bill of materials (Docker, x86)
docker build -t ops-base monitoring/demo && docker build -t ops-preflight:scan -f deploy/k8s/Dockerfile .
python security/scan_images.py ops-preflight:scan --write-sbom

# Start both stacks with the new versions
bash monitoring/deploy/smoke.sh
```

## Limits

- `pip-audit` data carries no severity, so any known vulnerability fails. The image scan stops only on CRITICAL ones with a fix. HIGH ones are not shown: on 2026-12-22 the third-party images had between 5 and 98 each.
- The scanner container gets the Docker socket, which gives it full control of the machine it runs on. It is pinned by digest.
- Pins were taken from the registries on 2026-12-22 and trusted from then on. No publisher signature was checked.
- vLLM 0.11.1 and what it needs are not in the DGX lock. The next version has a lock of its own, `requirements-vllm.lock` ([plan](vllm_upgrade.md)), which CI does not scan. vLLM 0.11.1 itself has [65 known vulnerabilities](vllm_vulnerabilities.md). Its other packages have not been scanned until `dgx_check.sh` has run there.
- Images are built where they are used and not published, so there is nothing to sign yet.

## Findings

**2026-12-24.** The first scan of vLLM 0.11.1 found [65 known vulnerabilities](vllm_vulnerabilities.md). CI had left vLLM out, and this page said only that it was not scanned. The Gateway now refuses the requests that could use them.

Grafana Alloy 1.23.0 replaced Promtail, which is end of life. With it went the only accepted image vulnerability, CVE-2026-37236. Alloy has no critical finding and runs without root. Its web page has no login, so it listens only inside its own container. The accepted Pillow vulnerability still has no fixed release.

**2026-12-22, second pass.** Until then only our own image was scanned.

- The eight third-party images had 39 critical findings with a fix (11 in Grafana 12.2.0, 10 in Promtail 3.2.0). All were updated. One finding was left, in Promtail.
- Jaeger 1 has no newer release, so the demo moved to Jaeger 2.
- The container had no PyJWT, so OIDC sign-in could not work there. It is installed now.
- The checksums of the Prometheus binaries were downloaded next to the binaries, which protects against a broken download but not against a replaced one. They are kept here now.
- A key file lying in the checkout would have been copied into the cluster image. The build now takes named folders only.

**2026-12-22, when the checks were added.**

- The demo image pinned `aiohttp==3.13.3`, which has 65 known advisories, fixed in 3.14.4 or later. The pin is now `3.14.5`.
- `pillow 13.0.0` (through matplotlib) has CVE-2026-137940, a crash in `ImageMath` on a crafted TIFF, with no fixed release. Accepted in `pip_allow.yaml` until 2027-03-15.
- gitleaks found 10 hits in the history, all false positives of its generic rule: job names in `results/*/queue_manifest.json`, and the dataset group names "GPT-4-API log" and "ChatGPT-Conversation log". No real secret was found.
