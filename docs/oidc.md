# OIDC bearer tokens

The Gateway and the Console accept an OIDC access token (a signed JWT) as an alternative to API keys. API keys keep working. Token checks use [`gateway/oidc.py`](../gateway/oidc.py), which needs `PyJWT[crypto]` (part of the `ops` and `dev` extras). Without PyJWT the Gateway still starts, and a configuration that has an `oidc` block fails with a clear error.

## Configuration

```yaml
oidc:
  issuer: https://idp.example/realms/ops      # must equal the token's iss
  audience: ops-gateway                        # must equal the token's aud
  jwks_uri: https://idp.example/realms/ops/certs   # https, or http on localhost only
  algorithms: [RS256, ES256]                   # asymmetric only; HS* and none are rejected at load time
  tenant_claim: team                           # claim that names the tenant
  tenants: {acme: alpha, platform: "-"}        # claim value -> tenant; "-" means every tenant (Console only)
  roles_claim: roles                           # Console only: claim that holds roles
  roles: {ops: operator, view: viewer}         # claim value -> viewer | operator | admin
  jwks_ttl_s: 300                              # optional
  jwks_min_refresh_s: 30                       # optional: at most one JWKS fetch per interval
  leeway_s: 30                                 # optional clock skew
```

The Gateway reads the block from its YAML configuration. The Console reads the same block from the file named by `OPS_CONSOLE_OIDC_FILE`, and the block must include `roles_claim` and `roles`.

## Browser sign-in for the Console

Add a `login` block to the Console's OIDC file and the sign-in page shows **Sign in with your organisation**:

```yaml
# issuer, audience, jwks_uri, tenant_claim, tenants, roles_claim and roles as above, then:
login:
  client_id: ops-console
  authorization_endpoint: https://idp.example/realms/ops/auth
  token_endpoint: https://idp.example/realms/ops/token
  redirect_uri: https://console.example/login/oidc/callback   # register exactly this at the provider
  scopes: [openid, profile]                                   # openid is required
```

It uses the authorization code flow with PKCE. `state` is bound to the browser by a cookie, lives 10 minutes and works once. An unfinished sign-in uses no memory on the server, so starting many cannot block others. The provider also returns a signed ID token, which must carry the matching `nonce` and be issued to `client_id`. For a confidential client, set `OPS_CONSOLE_OIDC_CLIENT_SECRET`, or `OPS_CONSOLE_OIDC_CLIENT_SECRET_FILE`. Tenant and role come from the same claims as below, so the **ID token** must contain them. The session ends when the ID token expires, or after an hour if that is sooner.

Signing out ends the Console session, not the session at the provider. If someone loses access at the provider, their Console session lasts until it expires.

## Grafana

Grafana has its own OIDC client. For a deployment that other people can reach, turn off the demo's anonymous access and set, for example:

```yaml
environment:
  GF_AUTH_ANONYMOUS_ENABLED: "false"
  GF_AUTH_DISABLE_LOGIN_FORM: "true"
  GF_AUTH_GENERIC_OAUTH_ENABLED: "true"
  GF_AUTH_GENERIC_OAUTH_CLIENT_ID: ops-grafana
  GF_AUTH_GENERIC_OAUTH_CLIENT_SECRET__FILE: /run/secrets/grafana_oidc
  GF_AUTH_GENERIC_OAUTH_AUTH_URL: https://idp.example/realms/ops/auth
  GF_AUTH_GENERIC_OAUTH_TOKEN_URL: https://idp.example/realms/ops/token
  GF_AUTH_GENERIC_OAUTH_API_URL: https://idp.example/realms/ops/userinfo
  GF_AUTH_GENERIC_OAUTH_SCOPES: openid profile email
  GF_AUTH_GENERIC_OAUTH_USE_PKCE: "true"
  GF_AUTH_GENERIC_OAUTH_ROLE_ATTRIBUTE_PATH: "contains(roles[*], 'ops') && 'Editor' || contains(roles[*], 'view') && 'Viewer'"
  GF_AUTH_GENERIC_OAUTH_ROLE_ATTRIBUTE_STRICT: "true"   # Without a mapped role there is no access.
```

On 2026-12-22 this block was tested with Grafana 12.2.0 and a local Keycloak 26.8.4 (`tests/keycloak_check.py --grafana`): nobody gets in without signing in, `ops` becomes Editor, `view` becomes Viewer, and an account without a role is refused. An earlier version of this block made every account of the provider a Viewer.

**Grafana does not separate tenants.** Everyone who gets in can see the figures of all tenants. Give these roles only to people who may, and send tenants to the Console. Prometheus, Alertmanager and Jaeger have no sign-in of their own. Keep them on a private network, or put a signing-in proxy in front.

## What is checked

A token is accepted only if all of these hold, otherwise the request gets 401: the header algorithm is on the allow-list, `kid` names a key in the issuer's JWKS, the key's own `alg` (if it has one) matches, the signature verifies, and `exp`, `iss` and `aud` are present and correct. `nbf` is enforced when present. A valid token whose tenant claim is missing or not in `tenants` gets 403. The Console also returns 403 when none of the token's roles is mapped.

The JWKS is cached. An unknown `kid` or an expired cache triggers a refetch, at most once per `jwks_min_refresh_s`, so random `kid` values cannot make the service hammer the issuer. The fetch refuses redirects, any status other than 200 and bodies over 1 MiB. If a refetch fails, the previous keys keep being used and `exp` is still enforced, so a signing key that the issuer has withdrawn stays trusted until a refetch succeeds. Each failure is logged as `OIDC signing keys could not be loaded`. If that happens before the first success, every token gets 401.

## Behaviour

- Gateway: the mapped tenant becomes the request group and gets the `infer` scope. An `X-Group` header that names a different tenant gets 403, as with API keys. Rejections count in `gateway_auth_rejected_total` under `unknown` (401) and `tenant` or `group_mismatch` (403).
- Console, bearer token: checked on every request. It never creates a session cookie, and `POST /login` still accepts API keys only.
- Console, browser sign-in: the ID token is checked once and opens a normal session.

## Limitations

- No single logout, refresh tokens or endpoint discovery. The two endpoints are written in the configuration.
- Tokens without a `kid` header are rejected, even if the JWKS has a single key.
- There is no token revocation list or introspection. A stolen token works until `exp`.
- The OIDC configuration is read at start-up. Changing it needs a restart, unlike the tenant key file.
- The Gateway grants the `infer` scope to every mapped tenant. Other scopes are not mapped from claims.
- CI uses locally generated keys and a fake provider. On 2026-12-22 the checks also passed against a real **Keycloak 26.8.4** in development mode, over HTTP on localhost: 12 of 12, plus one sign-in with Chromium. Run them with [`tests/keycloak_check.py`](../tests/keycloak_check.py), which also shows the Keycloak claim mappers this configuration needs. No other provider has been tried.
- On 2026-12-24 the same checks passed through [the TLS deployment](../monitoring/deploy/README.md) too: nginx, the Compose containers, and Keycloak over HTTPS with a private CA, 13 of 13, plus one sign-in with Chromium. Run them with [`tests/deploy_login_check.py`](../tests/deploy_login_check.py).
- The `PyJWT` and `cryptography` pins in `requirements-ops.txt` were not read from the DGX venv.
