# Limit a tenant now

Not an alert. Other runbooks send you here when one tenant's load hurts the rest.

| Way | Takes effect | Cost |
|---|---|---|
| Stop the tenant: remove its key, or set `revoked_at`, in `tenants_file` | Within 5 seconds, without a restart | All its new requests get 401. Needs `auth: required`. Running ones finish. |
| Lower its cap: `group_limits: {"<tenant>": 4}` in the Gateway YAML | Within 5 seconds, without a restart | Requests above the cap get 429, the newest waiting ones too. Answers that have begun finish. |
| Ask the tenant to slow down | When they answer | None. Do this in parallel. |

1. Tell the tenant what you are doing and why.
2. Prefer the cap. Stop the tenant if no cap is low enough, or if its key was stolen. `gateway_config_info` shows a new digest once the cap is in use.
3. Check that it worked: the tenant's `gateway_inflight` falls and the others' first-token time recovers.
4. Write it on the incident, and undo it when the load is over.

`configs/policies/burst_cap.yaml` is for the twin's simulations. The Gateway does not apply its rules.
