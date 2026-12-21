# Deployment hardening

**ROADMAP, NOT IMPLEMENTED.** The proposed deployment changes are listed alongside capabilities already available in the repo. Effort is relative. S is a small configuration change, M spans a service and its tests, and L requires coordinated changes across services or clusters.

| Item | Current state in this repo | Specific change | Effort |
|---|---|---|---|
| Gateway API-key authentication | Scoped bearer-key authentication and key rotation are available. The checked-in [demo config](../configs/gateway.yaml) sets `auth: "off"`. `OPS_API_KEY` is the separate outbound vLLM credential. [Gateway](../gateway/app.py) | Enable authentication in the deployment config and keep health checks and metrics on a restricted monitoring network. | M |
| Tenant identity | Credential-bound tenant identity is available and is off in the checked-in [demo config](../configs/gateway.yaml). With auth off, clients supply `X-Group`, so demo caps and budgets assume trusted callers. [Gateway](../gateway/app.py) | Enable auth and configure tenant keys before relying on tenant isolation in a deployment. | M |
| Ops Console authentication | Console routes enforce bearer or browser-session authentication, role checks and tenant scoping. Browser-session mutations require a CSRF header. The optional Prometheus credential stays server-side. [Console tests](../tests/test_console_auth.py) | Provision the key file and deploy the Console behind HTTPS. Wire the credentials and HTTPS origin into the demo deployment. | M |
| Non-root containers | The demo's custom Python image has no `USER` instruction, and Compose does not set a service user for those containers. The demo and notifier write to named log volumes. [Dockerfile](../monitoring/demo/Dockerfile) · [Compose](../monitoring/demo/compose.yml) | Set a fixed unprivileged UID and GID for the custom image. Prepare writable log and audit directories for that UID, retain read-only source mounts, and exercise startup and log shipping with fresh volumes. Check vendor images separately. | M |
| Alertmanager receivers | The Compose receiver sends to the notifier webhook. The standalone configuration also has a Watchdog route, with heartbeat configuration supplied separately. [Compose routes](../monitoring/demo/alertmanager.yml) · [Standalone routes](../monitoring/alertmanager.yml) | Keep the incident and Watchdog routes. Add a page route that sends to Slack and SMTP via mounted secrets, then continues to the notifier. Validate the configuration and test firing and resolved messages on a staging alert. | S |
| TLS termination | Demo service-to-service URLs use HTTP. Compose publishes the Console and monitoring ports on loopback and has no TLS reverse proxy. [Compose](../monitoring/demo/compose.yml) | Put a TLS reverse proxy in front of the externally used gateway and Console routes, with automated certificate renewal. Keep the application listeners private. Use TLS or mTLS for hops that cross a trust boundary, including external metric and alert destinations. | M |
| Secrets handling | Gateway upstream keys and Console Prometheus passwords accept file settings and reject simultaneous environment and file settings. [Gateway](../gateway/app.py) · [Console](../console/server.py) · [DGX Prometheus example](../monitoring/dgx/prom.example.yml) | Provision per-service secrets through the deployment secret store and mount them read-only where supported. Keep tokens out of Git, images, examples, URLs, and logs. Limit readership, rotate keys, and revoke exposed credentials before replacing them. | M |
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
