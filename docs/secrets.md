# Secrets

Every secret this repository uses, who reads it, and how to change it. Secrets are plain files with restricted permissions. A secret manager can write those files, but none is integrated or tested here.

**Rules.** Never put a secret in Git, an image, a URL you share, a command line or a log. Set either `NAME` or `NAME_FILE`, never both; the services refuse to start with both. Prefer the file: environment variables can be read by anyone who can inspect the process or container.

## Keys that our services check

Only SHA-256 digests are stored. The key itself is printed once, for the person who will use it.

| Where | Held in | Make a new one | Change or revoke |
|---|---|---|---|
| Gateway tenants | `tenants_file` in the Gateway YAML; the folder `OPS_DEPLOY_TENANTS_DIR` in the TLS deployment; Secret `gateway-keys` on Kubernetes | `python -m gateway.keys new <tenant>` | Add the new key, move the client over, then set `revoked_at` on the old one. Read again within 5 s. |
| Console users | `OPS_CONSOLE_KEYS_FILE`; the folder `OPS_DEPLOY_CONSOLE_KEYS_DIR`; Secret `console-keys` | `python -m console.keys new <role> --file <path>` | Remove the line. Read again within 5 s, and the open sessions of that key end. |
| Incident notifier | `keys_file` in the notifier YAML | `python -m incidents.auth new <name> --file <path>` | Remove the line. It works from the next request. Send a test alert afterwards. |

## Secrets that our services present to others

These have to be readable in plain text, so guard the files.

| Name | Read by | What a thief can do | Change it |
|---|---|---|---|
| `OPS_API_KEY` | Gateway, load tests, replay | Call vLLM directly, without quotas | Restart vLLM with the new `VLLM_API_KEY`, then the Gateway. Requests fail in between. |
| `OPS_DATABASE_URL` | Gateways that share limits, notifiers that share incidents, Consoles that share sign-ins. Each has its own user and database. | Gateway: lift or exhaust the limits of every team. Notifier: change or hide incidents. **Console: sign in as an admin**, by writing a session. No prompts and no keys are in there. | Set a new password in PostgreSQL (`ALTER ROLE gateway PASSWORD ...`, `notifier` or `console`) and in the Secret `database`, then restart those programs one after the other. |
| `PROM_PASSWORD` | Console | Read metrics, including tenant names | Replace at the Prometheus side, then restart the Console |
| `OPS_CONSOLE_OIDC_CLIENT_SECRET` | Console | Pose as the Console to the identity provider | Replace at the provider, then restart the Console. `OPS_CONSOLE_OIDC_FILE` itself holds no secret. |
| `OPS_JIRA_USER`, `OPS_JIRA_TOKEN` (names are set in the notifier YAML) | Notifier | Everything that the account may do in Jira, so use one that sees a single project | Make a new token at Atlassian, restart the notifier |
| The runner's key (`--key-file`) | [Repair runner](remediation.md) | Read what waits for a repair, and report a false result. It cannot approve. | Make a new one with `incidents.auth new runner --scope runner`, remove the old line |
| `OPS_NOTIFY_WEBHOOK_URL`, `OPS_PHONE_URL`, `OPS_SMTP_USER`, `OPS_SMTP_PASSWORD` (names are set in the notifier YAML) | Notifier | Send false alerts, or read them on an ntfy topic | Replace at the provider, restart the notifier, send a test alert |
| `OPS_HC_URL` | `monitoring/stack.sh`, the GPU job queue | Keep the heartbeat alive while monitoring is dead | New check at the heartbeat provider, then restart the stack |
| `GC_READ_TOKEN` | `scripts/export_gc_metrics.py` | Read all metrics in Grafana Cloud | Revoke in Grafana Cloud. It has no `_FILE` form. |
| Metrics write token | Prometheus on the DGX (`password_file`) | Write false metrics | Revoke in Grafana Cloud, replace the file |
| TLS private key | nginx, from `OPS_DEPLOY_TLS_DIR` | Pose as the server | New certificate, then restart the proxy. The development certificate lasts 7 days. |

## Give vLLM its own key

Without one, any user on the same host can call vLLM's port and skip the Gateway. Make the key and start vLLM with it in the environment. The `--api-key` option works too, but shows the key in the process list.

```bash
umask 077
python -c "import secrets; print(secrets.token_urlsafe(32))" > ~/.ops-vllm-key
VLLM_API_KEY=$(cat ~/.ops-vllm-key) vllm serve ...
OPS_API_KEY_FILE=~/.ops-vllm-key python -m gateway --config ...
```

- **TLS deployment.** Put the file in the folder `OPS_DEPLOY_TENANTS_DIR`, for example as `vllm.key`, and run Compose with `OPS_API_KEY_FILE=/run/gateway-keys/vllm.key`.
- **Kubernetes.** Add the file to the Secret `gateway-keys` and set `OPS_API_KEY_FILE=/run/gateway-keys/vllm.key` on the Gateway in your overlay.
- `/health` and `/metrics` of vLLM stay open. Prometheus needs no key, and the metrics still show traffic volumes.

- **TLS to vLLM**, if it runs on another machine: start it with `--ssl-certfile` and `--ssl-keyfile`, and write its URL in the Gateway configuration with `https://`. The Gateway refuses a certificate that it does not trust. For a private CA, set `SSL_CERT_FILE` to a bundle with that CA. Prometheus then has to scrape vLLM over HTTPS as well.

This has been tested with mocks, not with the B200 server.

## If a secret leaks

1. Revoke it first, then find out how it got out. The table says how.
2. If it was in Git, treat it as public. This repository is public, and deleting the commit does not take it back.
3. Look for its use: the audit log for our own keys, the provider's log for the others.
4. CI scans the whole Git history with gitleaks on every pull request. That finds a leak after the push, not before.
