# Supply-chain checks in CI

Three jobs in [`ci.yml`](../.github/workflows/ci.yml) run on every pull request and every push to main. Accepted risks live in [`security/`](../security/) and expire.

| Job | Tool | Fails when | Accepted risks |
|---|---|---|---|
| Dependency audit | `pip-audit` 2.10.1 | Any known vulnerability in the pinned DGX versions (`requirements-ops.txt`) or in the installed `ops`, `dev`, `online`, `stress` and `tracing` extras | [`security/pip_allow.yaml`](../security/pip_allow.yaml): id, reason and an expiry at most 90 days ahead. An expired or malformed entry fails the gate ([`pip_audit_gate.py`](../security/pip_audit_gate.py)). |
| Demo image scan | `trivy` (via `aquasecurity/trivy-action`, pinned by commit) | A CRITICAL vulnerability with a fix available in the image built from [`monitoring/demo/Dockerfile`](../monitoring/demo/Dockerfile) | [`security/trivyignore.yaml`](../security/trivyignore.yaml): trivy's `expired_at` field |
| Secret scan | `gitleaks` 8.30.1 (binary, SHA-256 checked) | A secret anywhere in the full Git history or the working tree | [`security/gitleaks.toml`](../security/gitleaks.toml): reviewed false positives only |

`gitleaks` has a custom rule, `ops-bearer-key`, for a literal Gateway or Console key (`Bearer <43+ characters>` or `OPS_..._KEY=<43+ characters>`). Only SHA-256 digests of keys belong in configuration.

## Limits

- `pip-audit` data carries no severity, so any known vulnerability fails, which is stricter than "critical or high". The trivy job is the one filtered by severity.
- The trivy job ignores vulnerabilities that have no fix yet (`ignore-unfixed`). Without that, an unfixable base-image finding would block every pull request.
- Only the demo image is scanned. The third-party images in the Compose files (Prometheus, Grafana, Loki, Jaeger and others) are not.
- The audit covers Python packages. It does not cover the DGX vLLM environment, which is separate.
- The gitleaks and trivy jobs were written without a Docker daemon or trivy available to the author, so the trivy job had not run before its first CI run. gitleaks and pip-audit were run locally with the same configuration.

## Findings when the checks were added (2026-12-22)

- The demo image pinned `aiohttp==3.13.3`, which has 65 known advisories, fixed in 3.14.4 or later. The pin is now `3.14.5`, the version the DGX pins and the tests run on. The image itself was not rebuilt or started by the author.
- `pillow 13.0.0` (through matplotlib) has CVE-2026-137940, a crash in `ImageMath` on a crafted TIFF, with no fixed release. Accepted in `pip_allow.yaml` until 2027-03-15.
- gitleaks found 10 hits in the history, all false positives of its generic rule: job names in `results/*/queue_manifest.json`, and the dataset group names "GPT-4-API log" and "ChatGPT-Conversation log". They are allow-listed by path and pattern. No real secret was found.
