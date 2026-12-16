# Deployment hardening

**ROADMAP, NOT IMPLEMENTED.** The changes below are proposed for a deployment beyond the local demo. Effort is relative. S is a small configuration change, M spans a service and its tests, and L requires coordinated changes across services or clusters.

| Item | Current state in this repo | Specific change | Effort |
|---|---|---|---|
| Gateway API-key authentication | The gateway uses `OPS_API_KEY` for outbound vLLM authentication. Incoming gateway routes have no API-key check. [Gateway](../gateway/app.py) | Require a scoped bearer API key on inference routes. Compare key digests in constant time, support rotation, and keep health checks and metrics on a restricted monitoring listener or network. Use separate credentials for client access and vLLM. | M |
| Tenant identity | The tenant is read from the unauthenticated `X-Group` request header (`gateway/app.py`, `proxy`). Any client can claim any group, so caps, budgets and the fairness results assume trusted callers. [Gateway](../gateway/app.py) | Derive the group from the authenticated credential, not the header; reject a mismatching `X-Group`. Do this together with the API-key row above. | M |
| Ops Console authentication | The Console serves its UI and API without checking a viewer credential. Compose publishes its port on loopback, and its optional Prometheus credential is read server-side. [Console](../console/server.py) · [Compose](../monitoring/demo/compose.yml) | Require scoped API keys for machine clients. For browser users, use an authenticated reverse-proxy session and keep service keys server-side. Apply separate permissions to read views and mutating requests. | M |
| Non-root containers | The demo's custom Python image has no `USER` instruction, and Compose does not set a service user for those containers. The demo and notifier write to named log volumes. [Dockerfile](../monitoring/demo/Dockerfile) · [Compose](../monitoring/demo/compose.yml) | Set a fixed unprivileged UID and GID for the custom image. Prepare writable log and audit directories for that UID, retain read-only source mounts, and exercise startup and log shipping with fresh volumes. Check vendor images separately. | M |
| Alertmanager receivers | The Compose receiver sends to the notifier webhook. The standalone configuration also has a Watchdog route, with heartbeat configuration supplied separately. [Compose routes](../monitoring/demo/alertmanager.yml) · [Standalone routes](../monitoring/alertmanager.yml) | Keep the incident and Watchdog routes. Add a page route that sends to Slack and SMTP via mounted secrets, then continues to the notifier. Validate the configuration and test firing and resolved messages on a staging alert. | S |
| TLS termination | Demo service-to-service URLs use HTTP. Compose publishes the Console and monitoring ports on loopback and has no TLS reverse proxy. [Compose](../monitoring/demo/compose.yml) | Put a TLS reverse proxy in front of the externally used gateway and Console routes, with automated certificate renewal. Keep the application listeners private. Use TLS or mTLS for hops that cross a trust boundary, including external metric and alert destinations. | M |
| Secrets handling | The gateway reads the upstream key from the environment. The Console and the DGX remote-write example support credential files. [Gateway](../gateway/app.py) · [Console](../console/server.py) · [DGX Prometheus example](../monitoring/dgx/prom.example.yml) | Provision per-service secrets through the deployment secret store and mount them read-only where supported. Keep tokens out of Git, images, examples, URLs, and logs. Limit readership, rotate keys, and revoke exposed credentials before replacing them. | M |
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

1. Authenticated tenant identity at the gateway (the largest gap for the governance claim).
2. Non-root containers and a real Alertmanager receiver (both small).
3. TLS termination and a CI secret scan.
