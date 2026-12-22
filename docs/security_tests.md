# Security attack tests

`python -m pytest tests/security` runs 117 attack cases against the real Gateway and Console over local HTTP, with a mock vLLM and a stand-in Prometheus. Each test's docstring names the attack. The suite is also part of the normal test run in CI. Phase 1, Group F.

| Area | Attacks tried | Cases |
|---|---|---:|
| Authentication bypass | malformed, duplicate and relocated keys; other methods and override headers; path spelling variants; request smuggling; static path traversal; planted, guessed and expired cookies | 75 |
| Tenant impersonation | forged `X-Group` (case, Unicode look-alikes, 7 000 characters, null bytes), proxy identity headers, tenant names in the body, spending another tenant's budget | 16 |
| Privilege escalation | revoked, expired, early and unscoped keys; client role hints; CSRF; edited, unsigned and re-signed JWT claims | 4 |
| Cross-tenant data | one tenant's key on every Console route with hints naming another; tenant names in errors and metrics | 2 |
| Abuse | 10 000 distinct bad keys, oversized headers and bodies, nested JSON, session flooding, 200 stalled connections | 18 |
| Log hygiene | every test ends by searching its request log, audit file and captured logs for each key it used and for that key's SHA-256; two self-checks prove the scan works | 2 |

## Result on 2026-12-22

```
$ pytest tests/security      # Python 3.11.18
117 passed
$ pytest tests/security      # Python 3.13.18
117 passed
```

To check that the tests can fail, 14 defences were broken one at a time (for example: ignore `X-Group` mismatches, accept duplicate `Authorization` headers, skip the CSRF check, write the key to the request log). The suite failed every time.

## Found and fixed

- **Nested JSON returned 500.** A sign-in or inference body nested past Python's recursion limit raised an unhandled `RecursionError`. On the Console this needed no key. Both services now treat it as a client error (401 and 400).

## Open

- **Slow headers are not timed out by the services.** aiohttp closes neither an idle connection nor one with unfinished headers (observed for 80 seconds). The test shows that 200 stalled connections do not stop other clients. It does not show that thousands would be harmless. Both services bind to loopback by default. The [TLS proxy](../monitoring/deploy/README.md) closes such a connection after 10 seconds. It does not limit connections per client.
- **`/metrics` has no key check by design** and lists tenant names once they have sent requests. Keep it on a private network.

## Not covered

TLS and nginx, the DGX host, vLLM itself, Grafana, Prometheus and Alertmanager, denial of service at volume, dependency vulnerabilities, and a review by anyone other than the author. These tests are not a penetration test.
