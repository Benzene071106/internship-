# Deployment hardening

**Status.** Merged: gateway bearer authentication and tenant isolation. In review: the Console sign-in and the local TLS deployment, external gateway key file, non-root Compose configuration and reload-failure alert. Not started in this change: production TLS, receiver setup, and HA or multi-cluster deployment. Effort is relative. S is a small configuration change, M spans a service and its tests, and L requires coordinated changes across services or clusters.

| Item | Current state in this repo | Specific change | Effort |
|---|---|---|---|
| Gateway API-key authentication | Scoped bearer-key authentication and key rotation are available. The checked-in [demo config](../configs/gateway.yaml) sets `auth: "off"`. `OPS_API_KEY` is the separate outbound vLLM credential. [Gateway](../gateway/app.py) | The [deployment configuration](../monitoring/deploy/gateway.yaml) requires an external tenant key file. A mock-upstream test covers startup refusal, authenticated requests, and file rotation. Verify Compose startup and restrict monitoring access before deployment. | M |
| Tenant identity | Credential-bound tenant identity is available and is off in the checked-in [demo config](../configs/gateway.yaml). With auth off, clients supply `X-Group`, so demo caps and budgets assume trusted callers. [Gateway](../gateway/app.py) | Enable auth and configure tenant keys before relying on tenant isolation in a deployment. | M |
| Ops Console authentication | Console routes enforce bearer or browser-session authentication, role checks and tenant scoping. Browser-session mutations require a CSRF header. The optional Prometheus credential stays server-side. [Console tests](../tests/test_console_auth.py) | Provision the key file and deploy the Console behind HTTPS. Wire the credentials and HTTPS origin into the demo deployment. | M |
| OIDC bearer tokens | The Gateway and the Console accept an OIDC JWT as an alternative to API keys: asymmetric signatures checked against a cached JWKS, `iss`, `aud`, `exp` and `nbf` checked, and tenant and role taken from configured claims. Tested with a local key and a fake JWKS in CI, and by hand against a local Keycloak 26.8.4 (`tests/keycloak_check.py`). The Console also has a browser sign-in with PKCE. [Details](oidc.md) · [Code](../gateway/oidc.py) | Test against the college's identity provider; single logout | M |
| Attack tests | `tests/security` runs 117 attack cases against the Gateway and Console in CI. It found and fixed one unhandled error. Slow-header connections are timed out by the TLS proxy, not by the services. [Details](security_tests.md) | Independent review; per-client connection limits in the TLS proxy | M |
| Non-root containers | The review branch assigns a fixed unprivileged UID to the Python image and its Compose services, with read-only roots and explicit writable mounts. On 2026-12-21, Docker Desktop 4.65.0 (Engine 29.2.1) confirmed the expected UIDs, read-only deployment roots, and demo logging to fresh volumes. [Deployment](../monitoring/deploy/README.md) | Verify upgrades with existing log volumes. Validate vendor service permissions separately. | M |
| Alertmanager receivers | The Compose receiver sends to the notifier webhook. The standalone configuration also has a Watchdog route, with heartbeat configuration supplied separately. [Compose routes](../monitoring/demo/alertmanager.yml) · [Standalone routes](../monitoring/alertmanager.yml) | Keep the incident and Watchdog routes. Add a page route that sends to Slack and SMTP via mounted secrets, then continues to the notifier. Validate the configuration and test firing and resolved messages on a staging alert. | S |
| TLS termination | The demo keeps HTTP. A separate [local deployment](../monitoring/deploy/README.md) defines a TLS proxy and mounted certificate files. On 2026-12-21, Docker Desktop 4.65.0 (Engine 29.2.1) verified the HTTP redirect, the five-minute HSTS header, and gateway authentication against a local mock. Production TLS was not run. | Verify the live proxy paths and use a trusted certificate with renewal for a production deployment. | M |
| Secrets handling | Gateway upstream keys and Console Prometheus passwords accept file settings and reject simultaneous environment and file settings. [Gateway](../gateway/app.py) · [Console](../console/server.py) · [DGX Prometheus example](../monitoring/dgx/prom.example.yml) | Provision per-service secrets through the deployment secret store and mount them read-only where supported. Keep tokens out of Git, images, examples, URLs, and logs. Limit readership, rotate keys, and revoke exposed credentials before replacing them. | M |
| Supply-chain scanning | CI runs `pip-audit` on the DGX versions, the container's locked packages and the installed extras, `trivy` on every image and deployment file, and `gitleaks` on the full history, also once a week. Images are pinned by digest and the container's packages by hash. A bill of materials is checked in and compared. [Details](supply_chain.md) | Run the DGX vLLM environment through `pip-audit`; sign images once they are published | S |
| Several vLLM replicas and Kubernetes | The Gateway routes over a list of vLLM URLs by requests in flight and skips a replica that refuses connections. Kustomize manifests deploy the Gateway and the Console, and CI tests them on kind with two mock replicas. No real GPU cluster was used. [Details](kubernetes.md) | Shared quota state for several Gateways; a tested vLLM GPU manifest | L |
| HA and multiple clusters | Compose provisions single monitoring services and explicitly disables Alertmanager clustering. The DGX example forwards metrics but does not define a multi-cluster topology. [Compose](../monitoring/demo/compose.yml) · [DGX Prometheus example](../monitoring/dgx/prom.example.yml) | Run redundant gateway and Console instances with shared authoritative quota and incident state. Assign a cluster label to telemetry. Use local scrapers with remote write to a central query tier, deduplicate replicas there, and have each Prometheus send alerts to all Alertmanager peers. Test failure and recovery of a replica and a site. [Alertmanager HA](https://prometheus.io/docs/alerting/latest/high_availability/) | L |

## Worked Alertmanager example

This proposed routing example preserves the notifier for ordinary alerts and also sends page alerts to the on-call channels. Replace the example addresses, provision the Slack webhook for the intended channel, and mount the three files shown under `/run/secrets` read-only. Run `amtool check-config <file>` before deploying. [Alertmanager v0.28.1 configuration reference](https://github.com/prometheus/alertmanager/blob/v0.28.1/docs/configuration.md)

```yaml
route:
  receiver: notifier
  group_by: [alertname, group, severity]
  routes:
    - matchers: ['alertname="Watchdog"']
      receiver: heartbeat
    - matchers: ['severity="page"']
      receiver: on-call
      continue: true
    - receiver: notifier

receivers:
  - name: notifier
    webhook_configs:
      - url: http://notifier:8010/alerts
        send_resolved: true
  - name: heartbeat
    webhook_configs:
      - url_file: /run/secrets/ops_heartbeat_url
  - name: on-call
    slack_configs:
      - channel: "#ops-alerts"
        api_url_file: /run/secrets/ops_slack_webhook
        send_resolved: true
    email_configs:
      - to: oncall@example.invalid
        from: alertmanager@example.invalid
        smarthost: smtp.example.invalid:587
        auth_username: alertmanager@example.invalid
        auth_password_file: /run/secrets/ops_smtp_password
        require_tls: true
        send_resolved: true
```

## Order of work

1. Enable authenticated tenant identity in the deployment config.
2. Non-root containers and a real Alertmanager receiver (both small).
3. TLS termination and a CI secret scan.
