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
| | Change code or dependencies | Pinned actions, `pip-audit`, `trivy`, `gitleaks`, required tests | One maintainer can merge without a second reviewer. Images are not signed. |
| **R**epudiation | Deny a sign-in or a rejected request | Audit records for rejections, key reloads, sign-ins and sign-outs, and for the configuration at each start | Successful API calls are in the request log, not in the audit chain. |
| | Hide slow or failed requests from the SLO figures | None | Any client may send `X-Probe: 1`. It does not get around limits. |
| **I**nformation disclosure | Read prompts from logs | The request log and traces hold sizes and timings, never text | vLLM's own logs are outside this repository. |
| | Read another tenant's metrics | Tenant-scoped Console keys. Tested. | `/metrics` lists tenant names without a key. |
| | Read traffic on the wire | TLS proxy | Plain HTTP between the proxy, the Gateway and vLLM |
| **D**enial of service | One tenant floods the GPU | Per-tenant in-flight caps, tokens and requests per minute, and daily token budgets. The caps were tested on mocks, a T4 and a B200, the rest on mocks. | Limits are counted in one Gateway process. |
| | Exhaust the Gateway | Body and header limits; bounded metrics and audit records; the proxy drops slow headers after 10 s. Tested. | No limit on connections per client |
| | Fill the disk with request logs | The Gateway serves on without its log and opens a ticket. `log_keep_days` deletes old files. Tested. | Lost rows are missing from usage and cost reports. |
| | One vLLM replica dies | Requests move to another replica. Tested on kind. | Streams on the dead replica fail. The Gateway itself is a single point of failure. |
| **E**levation of privilege | A viewer uses operator or admin routes | Role check on every route; CSRF token for browser changes. Tested. | |
| | Break out of a container | Non-root, read-only root, no capabilities, no service-account token. Tested. | |
| | Skip the Gateway and call vLLM directly | Kubernetes network policy. Tested on kind. | **On a shared host any local user can reach vLLM's port** unless vLLM has its own key. |

## Most important gaps

1. Set a vLLM API key, and notifier keys, wherever other people share the host.
2. Give vLLM, Prometheus and Alertmanager a private network of their own outside Kubernetes too.
3. Get a review from someone who did not write the code.
