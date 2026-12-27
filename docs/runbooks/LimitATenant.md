# Limit a tenant now

Not an alert. Other runbooks send you here when one tenant's load hurts the rest.

| Way | Takes effect | Cost |
|---|---|---|
| Stop the tenant: remove its key, or set `revoked_at`, in `tenants_file` | Within 5 seconds, without a restart | All its new requests get 401. Needs `auth: required`. Running ones finish. |
| Lower its cap: `group_limits: {"<tenant>": 4}` in the Gateway YAML | After a Gateway restart | **The restart ends every running stream, of every tenant.** Requests above the cap get 429. |
| Ask the tenant to slow down | When they answer | None. Do this in parallel. |

1. Tell the tenant what you are doing and why.
2. Pick the first way if users are waiting now and the restart would hurt more than it helps.
3. Check that it worked: the tenant's `gateway_inflight` falls and the others' first-token time recovers.
4. Write it on the incident, and undo it when the load is over.

`configs/policies/burst_cap.yaml` is for the twin's simulations. The Gateway does not apply its rules.
