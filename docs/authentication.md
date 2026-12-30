# Authentication

How callers of the Gateway and the Console prove who they are, and what is recorded. Tokens from an identity provider: [OIDC](oidc.md). Keys of the incident notifier: [incident lifecycle](incident_lifecycle.md#who-may-call-the-api).

## Gateway API-key authentication

For an authenticated gateway, copy the local compatibility config next to `configs/gateway.yaml`, set `auth: required` or omit the auth field, and add the tenant entries. The checked-in `configs/gateway.yaml` explicitly uses `auth: "off"` for the existing demos and benchmark clients. Startup warns in off mode.

Generate a key with `python -m gateway.keys new <tenant>` from a private terminal. Supply the displayed bearer key to the client without saving or logging the plaintext. Add only the YAML digest entry to the gateway configuration. For an existing tenant, append the generated key item under its existing `keys` list. Tenant scopes default to `infer`. Clients send an Authorization bearer header. A supplied `X-Group` must match the authenticated tenant exactly.

Add a replacement key before retiring the old one. Lifecycle timestamps use an explicit timezone. To revoke a key, set `revoked_at` or remove its item, then atomically replace the configuration file. The gateway checks for tenant changes every five seconds. Failed reloads retain the previous configuration, increment `gateway_auth_reload_failures_total`, log a generic error, and retry at the next check. Revocation applies to subsequent requests. Changing auth mode requires a restart.

Two things need more than a key. `X-Probe: 1`, which keeps a request out of the SLO figures, counts only for a tenant with `scopes: [infer, probe]`. Without that scope the request is served and counted as an ordinary one. `priority` other than 0 gets 400, so that no tenant can jump the queue of a vLLM that uses priority scheduling.

A request may use only the fields that plain text needs. Others, such as `tools`, JSON schemas, `logit_bias` and images, get 400, because the vLLM version in use has [known flaws](vllm_vulnerabilities.md) in them. `extra_request_fields` in the Gateway configuration allows a field again. With `auth: off` nothing is refused.

Each tenant has its own part of vLLM's prefix cache: the Gateway sets `cache_salt` from the tenant's name. In a shared cache, a fast first token tells one tenant that another one sent the same prompt. The price is that tenants no longer speed up each other's common system prompts. A client's own `cache_salt` still separates its users within the tenant. Turn this off with `isolate_prefix_cache: false`, for example for a server that rejects the field. vLLM 0.11.1 supports the field according to its source. It has been tested here on a mock only. With `auth: off` nothing is added.

Keep `/metrics` and `/health` on a private network. These endpoints do not require a tenant key. Authenticated quota recovery uses only request records written in authenticated mode. When switching from `auth: off` to `auth: required`, the gateway ignores earlier unauthenticated usage rows. That day's budgets reset once for tenants with only unauthenticated usage. `OPS_API_KEY` remains the separate upstream vLLM credential.

## Ops Console authentication

Set `OPS_CONSOLE_KEYS_FILE` to a private, read-only file provisioned outside the repository. Each nonblank line is `<role> <tenant-or-dash> <sha256hex>`, optionally followed by `name=<person>`, which the audit log shows, and an expiry time with a timezone. A session never outlives its key. Use a dash for access across tenants. `python -m console.keys new operator --file <path>` prints a new key once and appends its digest line (`--tenant <name>` limits it to one tenant, `--name asha` says whose it is, `--days 90` makes it expire). Keep plaintext keys out of the file and logs. The Compose demo is the exception: it prints a throwaway key to its own container log. Without a configured key file, protected routes deny access.

Use an `Authorization: Bearer` header for API clients. Viewers can use GET, while operators can also use What-if and Blame. Admins can use all methods. Tenant-scoped keys see only their tenant's metrics, alerts and SLOs. Their What-if calls use their own tenant. Fleet-wide aggregates and the recorded cross-tenant Blame example are restricted to unscoped keys. Curves contain shared model evidence.

For browser access, open `/login` on the Console origin and enter your key. Browser sign-in requires HTTPS (or a browser that treats localhost as secure) because the session cookie is Secure and `__Host-` prefixed. `POST /login` returns a CSRF token for cookie-authenticated mutations via `X-CSRF-Token`. The dashboard only reads data. The page also offers single sign-on when [OIDC](oidc.md#browser-sign-in-for-the-console) is configured. Sign out (`POST /logout`) ends the session on the server. A session also expires after one hour. At most 1024 sessions are open; beyond that, the key with the most sessions loses its oldest one.

Every Console response carries a Content-Security-Policy that runs only the Console's own scripts, and may not be shown in a frame. What-if verdicts are kept in the SQLite file named by `CONSOLE_AUDIT`, otherwise in a private temporary folder until the Console restarts. [Several Consoles](high_availability.md#two-consoles) keep them, and the sessions, in PostgreSQL.

Replace the key file atomically to rotate or revoke keys. The Console checks it every five seconds. It retains the last good keys on reload errors and invalidates sessions for removed or changed keys after a successful reload. The public `GET /healthz` exposes `console_auth_rejections_total` and `console_auth_reload_failures_total` in Prometheus text format. The Prometheus credential stays server-side.

## Authentication audit and file-backed secrets

Set `OPS_AUDIT_LOG` to a file in a private writable directory to record who did what at the Gateway, the Console or the incident notifier. At every start the Gateway also records `config_loaded` with the digest of its configuration, SLO and policy files. Use a separate file for each service. Entries use fixed event labels and anonymous, service, or authenticated actors. For the gateway, only scope and group-mismatch rejections name a tenant as the actor. The Console also records sign-in and sign-out, and its actors are a role with an optional tenant, such as `viewer` or `operator:alpha`. The notifier records each acknowledgement, assignment and resolution, and [silenced alerts](incident_lifecycle.md#silences). Every service records the first use of a key in each hour as `key_used`, not every request, and at most one refusal a second for each reason and actor. `OPS_AUDIT_EVERY=1` records every accepted and every refused request. That costs one flushed disk write for each request, one after the other, and lets anyone who can reach the service push older entries out of the rotated files, so it is off by default. After a key file changes, `key_added`, `key_removed`, `key_revoked` and `key_changed` say what changed. The services log a generic message if a write fails. Use directory ACLs on Windows and a private directory on Unix, where the audit file uses mode `0600`.

| Optional field | Holds |
|---|---|
| `key_id` | Gateway: `tenant/id` of the key. Console and notifier: whose key it is, or the person's name at the identity provider |
| `source` | The caller's address. Behind a proxy, set `OPS_TRUST_PROXY=1` to take it from `X-Real-IP`, and only if the proxy overwrites that header |
| `route` | The route's own name, never the text that the client typed |
| `request_id` | Also returned to the client, as `X-Trace-Id` (Gateway) or `X-Request-Id` (Console). For incident actions, the incident's ID |

These are personal data. See [what is kept and how to delete it](data.md).

Each service records at most one rejected request per reason and actor each second per process. Metrics count suppressed records, dropped records, successful rotations, and failed rotations. Reload records bypass throttling. If rotation fails, the service retries on the next write. It can temporarily exceed the cap to preserve reload records. If the active file itself is unwritable, reloads wait in process memory and can be lost if the process exits.

Segments rotate at `OPS_AUDIT_MAX_BYTES` (default 64 MiB) with `OPS_AUDIT_KEEP` older files (default 5). A sustained flood lasting about `OPS_AUDIT_KEEP` rotation periods can push legitimate events out of the kept files. Ship rotated segments off the host before they age out. Rotation bounds disk use when it succeeds.

Run `python -m audit.verify <file>` on a finished log or stable snapshot. Pass `--prev-head <hash>` for a rotated segment using the saved head of its predecessor. Save each verified head hash and record count independently, then verify them again with `--expect-head <hash> --expect-count N`. The unkeyed chain detects accidental damage and partial edits by someone who does not rewrite the whole file. Removing complete records from the end goes undetected without a saved checkpoint. Someone who can write the file can recompute the entire chain. The Console reports its audit counters (`console_audit_*`) on `/healthz`. No alert rule covers them yet, because the demo Prometheus does not scrape the Console.

The gateway, replay, cross-check, and Twinpipe client accept `OPS_API_KEY_FILE`. The Console accepts `PROM_PASSWORD_FILE`, and the monitoring stack accepts `OPS_HC_URL_FILE`. Notifier webhook URL and SMTP settings named in the notification configuration accept a corresponding `_FILE` variable. Set only the original setting or its file variant. Files are read without trailing newlines. Keep them outside the repository.

For the separate local TLS Compose configuration and key-file setup, see the [deployment guide](../monitoring/deploy/README.md).
