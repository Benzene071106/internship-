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

## What is checked

A token is accepted only if all of these hold, otherwise the request gets 401: the header algorithm is on the allow-list, `kid` names a key in the issuer's JWKS, the key's own `alg` (if it has one) matches, the signature verifies, and `exp`, `iss` and `aud` are present and correct. `nbf` is enforced when present. A valid token whose tenant claim is missing or not in `tenants` gets 403. The Console also returns 403 when none of the token's roles is mapped.

The JWKS is cached. An unknown `kid` or an expired cache triggers a refetch, at most once per `jwks_min_refresh_s`, so random `kid` values cannot make the service hammer the issuer. The fetch refuses redirects, any status other than 200 and bodies over 1 MiB. If a refetch fails, the previous keys keep being used and `exp` is still enforced, so a signing key that the issuer has withdrawn stays trusted until a refetch succeeds.

## Behaviour

- Gateway: the mapped tenant becomes the request group and gets the `infer` scope. An `X-Group` header that names a different tenant gets 403, as with API keys. Rejections count in `gateway_auth_rejected_total` under `unknown` (401) and `tenant` or `group_mismatch` (403).
- Console: the token is checked on every request. It never creates a session cookie, and `POST /login` still accepts API keys only.

## Limitations

- No browser sign-in (authorization code with PKCE, state and nonce). Console OIDC is bearer-token only, so a person needs a tool that attaches the token.
- Tokens without a `kid` header are rejected, even if the JWKS has a single key.
- There is no token revocation list or introspection. A stolen token works until `exp`.
- The OIDC configuration is read at start-up. Changing it needs a restart, unlike the tenant key file.
- The Gateway grants the `infer` scope to every mapped tenant. Other scopes are not mapped from claims.
- Tested only with locally generated RSA and EC keys and a fake JWKS server. It has not been run against Keycloak or another real issuer.
- The `PyJWT` and `cryptography` pins in `requirements-ops.txt` were not read from the DGX venv.
