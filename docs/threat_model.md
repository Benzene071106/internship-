# Threat model

Scope: the Gateway, the Console, the incident notifier and the monitoring stack around one or more vLLM servers. Written by the authors on 2026-12-22 and not reviewed by anyone else. "Tested" means a test in this repository covers it.

## What we protect

1. **Fair access to the GPU.** One tenant must not take another's share.
2. **Tenant separation.** One tenant must not act as another or see another's data.
3. **Prompts and completions.** They pass through and must not be stored.
4. **Credentials.** API keys, the vLLM key, the Prometheus password and notification webhooks.
5. **Trustworthy alerts.** An attacker or a fault must not be able to silence them unnoticed.

## Trust boundaries

Clients are untrusted. The TLS proxy, Gateway and Console form the edge. vLLM, Prometheus and Alertmanager are internal, have no authentication of their own here, and must stay on a private network. The notifier is internal too, with optional keys. Anyone with a shell on the host, or with write access to the main branch, is trusted completely.

## Threats

| | Threat | Defence today | Left over |
|---|---|---|---|
| **S**poofing | Guess, replay or forge a credential | 256-bit random keys stored as SHA-256 digests; expiry and revocation without a restart; signed OIDC tokens with an algorithm allow-list. Tested. | A stolen key works until it is revoked. No client certificates. |
| | Claim another tenant with `X-Group` | Tenant comes from the credential; a mismatch gets 403. Tested. | `auth: off` (demo only) trusts the header. |
| | Send fake alerts, or acknowledge a real incident as someone else | Keys with separate scopes for people and Alertmanager; the timeline uses the key's name. Without keys the notifier listens on loopback only, unless told otherwise. Tested. | Keys are optional on loopback, so any local user can call it there. |
| **T**ampering | Edit the audit log | Hash chain, checked by `audit.verify`. Tested. | Someone who can write the file can rebuild the chain. Ship segments off the host. |
| | Change code or dependencies | Actions pinned by commit, images by digest, the container's packages and the Prometheus binaries by hash. `pip-audit`, `trivy` on every image, `gitleaks`, and a [bill of materials](supply_chain.md) that shows package changes in review. Tested. | **`main` is not protected on GitHub**, so one account can push past every check. Images are not signed. The DGX packages have a hash lock, but the running environment is older than it, and vLLM is not in it. The model has no pinned version; [a script](supply_chain.md#model-weights) compares the files with Hugging Face when someone runs it. |
| **R**epudiation | Deny a sign-in or a rejected request | Audit records with key, address and request ID for rejections, sign-ins, key changes, the first use of a key in each hour, incident actions and silences. Tested. | Single successful calls are in the request log, not in the audit chain. Alertmanager does not check who silences an alert. |
| | Hide slow or failed requests from the SLO figures | `X-Probe` counts only for a key with the `probe` scope, and the TLS proxy removes it. Tested. | `auth: off` accepts it from anyone. It does not get around limits. |
| **I**nformation disclosure | Read prompts from logs | The request log and traces hold sizes and timings, never text | vLLM's own logs are outside this repository. |
| | Read another tenant's metrics | Tenant-scoped Console keys. Tested. | `/metrics` lists tenant names without a key. |
| | Learn another tenant's prompts by timing the shared prefix cache | The Gateway sets a separate vLLM `cache_salt` for each tenant. Tested on a mock, not on a GPU. | Traffic that skips the Gateway, and `auth: off` |
| | Read traffic on the wire | TLS proxy: TLS 1.2 or later, forward secrecy only. Tested. | Plain HTTP between the proxy, the Gateway and vLLM by default. [vLLM can use TLS](secrets.md#give-vllm-its-own-key), and the Gateway then checks its certificate (tested on a mock). |
| **D**enial of service | One tenant floods the GPU | Per-tenant in-flight caps, tokens and requests per minute, and daily token budgets. In-flight limits count every sequence, and a client that hangs up still pays for the tokens it received. The caps were tested on mocks, a T4 and a B200, the rest on mocks. | Limits are counted in one Gateway process. A chat without `max_tokens` reserves 1 token unless `default_max_tokens` is set. |
| | Exhaust the Gateway | Body and header limits; bounded metrics and audit records; the proxy drops slow headers after 10 s and allows 100 requests at once per address. Tested. | Idle connections are not counted. Users behind one address share the limit. |
| | Lock other people out of the Console | Unfinished sign-ins use no server memory. A full session table drops sessions of whoever has the most. Tested. | |
| | Fill the disk with request logs | The Gateway serves on without its log and opens a ticket. `log_keep_days` deletes old files. Tested. | Lost rows are missing from usage and cost reports. |
| | Crash vLLM, or read or change another tenant's answer, with a request that uses one of its known flaws | The Gateway passes on only the fields that plain text needs. Tested on a mock. | **vLLM 0.11.1 has [65 known vulnerabilities](vllm_vulnerabilities.md)** until it is upgraded. |
| | One vLLM replica dies | Requests move to another replica. Tested on kind. | Streams on the dead replica fail. The Gateway itself is a single point of failure. |
| **E**levation of privilege | A viewer uses operator or admin routes | Role check on every route; CSRF token for browser changes. Tested. | |
| | Run commands through the [repair runner](remediation.md) | No shell, commands only from the runner's own catalog, parameters checked against a pattern, approval by a second person, and the runner's key cannot approve. Tested. | Whoever takes over the notifier can start what the catalog has. The runner has the rights of its user, so give it few. |
| | Break out of a container | Our containers: non-root, read-only root, no capabilities, no service-account token. Third-party ones in Compose: read-only root, no capabilities. Tested. | |
| | Skip the Gateway and call vLLM directly | On Kubernetes, all traffic is closed unless a policy opens it. Tested on kind. Elsewhere, [a key for vLLM](secrets.md#give-vllm-its-own-key). | **On a shared host any local user can reach vLLM's port** until that key is set, and [CVE-2026-48746](vllm_vulnerabilities.md) gets around the key. |

## Most important gaps

1. [Protect `main`](branch_protection.md) on GitHub. Every check in CI is advice until then.
2. [Upgrade vLLM](vllm_upgrade.md) when the GPU tests have ended.
3. Set [a vLLM API key](secrets.md#give-vllm-its-own-key), and notifier keys, wherever other people share the host.
4. Give vLLM, Prometheus and Alertmanager a private network of their own outside Kubernetes too.
5. Get a review from someone who did not write the code.
