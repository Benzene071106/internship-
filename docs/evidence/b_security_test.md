# Security Test Evidence - Ops Preflight Demo

- **Date:** 2026-12-28
- **Commit tested:** `033c5be` (`main` baseline; `fix/gateway-validation` at `c85928e`, `fix/null-byte-auth` at `9d73959`)
- **Stacks specified:** Gateway `monitoring/deploy/compose.yml` (auth-enabled); Console `http://localhost:13001`
- **27 December check:** No separate 27 Dec security test notes or screenshots were found in the local clone or remote branches.
- **Environment blocker:** `docker` is not on `PATH` and `Docker Desktop.exe` was not found on this laptop, so live stack attempts below are recorded as `not run`.

| # | What I tried (exact command, key removed) | What I expected | What happened (status code and message) | Result | Screenshot | Fix PR if any |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | Gateway with no key | 401/403 unauthorized | not run (Docker unavailable) | not run | `01-no-key.png` (missing) | none |
| 2 | Gateway with a made-up key | 401/403 unauthorized | not run (Docker unavailable) | not run | `02-made-up-key.png` (missing) | none |
| 3 | Gateway with a revoked key | 401/403 unauthorized | not run (Docker unavailable) | not run | `03-revoked-key.png` (missing) | none |
| 4 | Team A key with `X-Group` set to team B | 401/403/400 rejected | not run (Docker unavailable) | not run | `04-cross-team-header.png` (missing) | none |
| 5 | Broken JSON to Gateway | 400 bad request | not run (Docker unavailable) | not run | `05-broken-json.png` (missing) | none |
| 6 | Oversized body to Gateway | 413/400 rejected | not run (Docker unavailable) | not run | `06-oversized-body.png` (missing) | none |
| 7 | Gateway request with `max_tokens: -1` | 400 refused | not run (Docker unavailable) | not run | `07-max-tokens-neg1.png` (missing) | PR 227 (closed; rebuilt on `main`) |
| 8 | Console `/api/state` with no key | 401/403 unauthorized | not run (Docker unavailable) | not run | `08-console-no-key.png` (missing) | none |
| 9 | Console `/api/state%00` (extra hardening; existing security tests already passed without it) | 400 rejected | not run (Docker unavailable) | not run | `09-console-null-byte.png` (missing) | PR 228 (merged; test in PR 231) |
| 10 | Burst from Team A while Team B sends normal requests | Team A throttled, Team B succeeds | not run (Docker unavailable) | not run | `10-burst-vs-normal.png` (missing) | none |
