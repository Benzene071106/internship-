# SyntheticProbeFailing

**Meaning:** `monitoring/probe.py` sends a one-token request through the Gateway every 30 seconds, and none has worked for 3 minutes. No more specific alert explains it. The usual reason is a hang while no user sends traffic, for example at night.

1. Why does it fail? Look at `synthetic_probe_requests_total` by `result`:
   - `timeout`: no token within 10 s. Go to [GatewayStalled](GatewayStalled.md).
   - `connection`: the Gateway does not answer the probe. Go to [GatewayDown](GatewayDown.md).
   - `http_401` or `http_403`: the probe's own key expired or was removed. Users are not affected. Make a new key.
   - `http_429`: the probe's tenant is over its limit. Users are not affected. Give it its own tenant.
   - `http_5xx`, `no_token` or `invalid`: read the Gateway log for the same minute.
2. Send one request by hand with a user's settings, to learn whether users are affected.
3. Resolves within 2 minutes after a probe works.
