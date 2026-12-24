# Security attack tests

`python -m pytest tests/security` runs 219 attack cases against the real Gateway and Console over local HTTP, with a mock vLLM and a stand-in Prometheus. Each test's docstring names the attack. The suite is also part of the normal test run in CI. Phase 1, Group F.

| Area | Attacks tried | Cases |
|---|---|---:|
| Authentication bypass | malformed, duplicate and relocated keys; other methods and override headers; path spelling variants; request smuggling; static path traversal; planted, guessed and expired cookies | 75 |
| Tenant impersonation | forged `X-Group` (case, Unicode look-alikes, 7 000 characters, null bytes), proxy identity headers, tenant names in the body, spending another tenant's budget | 16 |
| Privilege escalation | revoked, expired, early and unscoped keys; client role hints; CSRF; edited, unsigned and re-signed JWT claims | 4 |
| Cross-tenant data | one tenant's key on every Console route with hints naming another; tenant names in errors and metrics | 2 |
| Abuse | 10 000 distinct bad keys, oversized headers and bodies, nested JSON, session flooding, 200 stalled connections | 18 |
| Fair access | several generations packed into one request, output caps spelled so that they are not counted, hanging up before the usage report, queue priority, false probe marks, prefix-cache timing, text that floods the request log or breaks `/metrics`, answers longer than the tenant's ceiling, prompts that look small to the fair queue | 58 |
| Known vLLM flaws | fields and values that crash vLLM 0.11.1, run code in it or change other tenants' answers, also written as text or as `5.0` ([list](../tests/security/test_attack_vllm_flaws.py)) | 31 |
| Console, person against person | blocking other people's single sign-on, pushing out their sessions, overflowing What-if, planting its history file, flooding Prometheus, injected scripts and framing | 13 |
| Log hygiene | every test ends by searching its request log, audit file and captured logs for each key it used and for that key's SHA-256; two self-checks prove the scan works | 2 |

## Result on 2026-12-22

```
$ pytest tests/security      # Python 3.11.18
117 passed
$ pytest tests/security      # Python 3.13.18
117 passed
$ pytest tests/security      # Python 3.13.18, after the second round below
183 passed
$ pytest tests/security      # Python 3.13.18, 2026-12-24, with the fair queue and the filter for request fields
219 passed
```

To check that the tests can fail, 14 defences were broken one at a time (for example: ignore `X-Group` mismatches, accept duplicate `Authorization` headers, skip the CSRF check, write the key to the request log). The suite failed every time.

## Found and fixed

- **Nested JSON returned 500.** A sign-in or inference body nested past Python's recursion limit raised an unhandled `RecursionError`. On the Console this needed no key. Both services now treat it as a client error (401 and 400).

## Second round, 2026-12-22

A second read of the code, again by the authors, found gaps that the first 117 cases had missed. Each was reproduced before it was fixed, and 60 of the first 61 new cases failed on the old code. Five more cover a new ceiling on answer length.

| Gap | What an attacker could do | Now |
|---|---|---|
| In-flight limits counted requests | Hold 500 generations with one request at a limit of 1, using a prompt list or `n` | Every generation counts |
| Usage was known only at the end | Read nearly the whole answer, hang up, and pay nothing from the daily budget or the per-minute limit | Charged for what was generated |
| Output cap misread | Send a small `max_completion_tokens` with a large `max_tokens` on `/v1/completions`, and have 1 token reserved | Read as vLLM reads it |
| One prefix cache for all tenants | Learn from a fast first token that another tenant sent the same prompt | One `cache_salt` per tenant (mock only) |
| Any key could mark probes | Hide slow requests from the SLO figures | Needs the `probe` scope |
| Client text copied to the log | Write 900 kB into the request log with one request, through `model` | Bounded |
| `X-Group` that is not text, with `auth: off` | Make `/metrics` fail until a restart, which blinds the alerts | 400 |
| Unknown body charset | Cause an unhandled 500 | 400 |
| Table of unfinished sign-ins | Block single sign-on for everyone, without a key | No table |
| Shared session table | Sign the admin out by signing in 1024 times as a viewer | The flooder loses its own sessions |
| What-if history at a fixed name in `/tmp` | Plant or read the file as another user of the host | Private folder |
| No limit on `/api/state` | Send about 30 Prometheus queries with each reload, to the server that evaluates the alerts | One set of queries per view every 2 seconds |
| No browser security headers | Nothing alone. They limit the damage of a script injection | CSP by script hash, no framing |

## Third round, 2026-12-24

Attacks on the new fair queue. Five of the six new cases failed on the code of that day.

| Gap | What an attacker could do | Now |
|---|---|---|
| Prompt size misread | Hide a long prompt in `tools` or `documents`, or as numbers such as `5.0`, and pass the queue as a small request | Every field that vLLM reads counts |
| A chat without a cap counted as 1 token | Ask for endless answers and keep the first place in the queue | `default_max_tokens` applies with the queue on |
| Console keys never expired | Use a leaked key until somebody notices | Optional expiry, also for the sessions it opened |

## Open

- **Slow headers are not timed out by the services.** aiohttp closes neither an idle connection nor one with unfinished headers (observed for 80 seconds). The test shows that 200 stalled connections do not stop other clients. It does not show that thousands would be harmless. Both services bind to loopback by default. The [TLS proxy](../monitoring/deploy/README.md) closes such a connection after 10 seconds. It does not limit connections per client.
- **`/metrics` has no key check by design** and lists tenant names once they have sent requests. Keep it on a private network.

## Not covered

The DGX host, vLLM itself (see [`stress/security_gpu.py`](../stress/security_gpu.py), not run on a GPU yet), Grafana, Prometheus and Alertmanager, denial of service at volume, dependency vulnerabilities, and a review by anyone other than the author. These tests are not a penetration test.
