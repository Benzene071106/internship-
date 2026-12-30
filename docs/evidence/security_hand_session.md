# Attacks typed by hand on a laptop, 30 December 2026

**Result: 14 of 14 attacks that gave a result were stopped. Two more gave no result.** This is not an independent test. The project's owner ran the commands, but Claude, which also wrote the repair, wrote all of them. No attack was of the owner's own design.

- 15:44 to 15:48 IST, commit `13598c8`, Windows PowerShell 5.1, target `scripts/attack_target.py`: Gateway and Console with sign-in on, no TLS proxy, no container, vLLM and Prometheus faked.
- The record is the text of the PowerShell window, without the keys. There are no screenshots. The keys were made for this one run.

| # | Attack | Blocked means | Answer | Result |
|---|---|---|---|---|
| 0 | An honest request | 200 | 200 | control good |
| 1 | No key | 401 | 401 | blocked |
| 2 | A made-up key | 401 | 401 | blocked |
| 3 | A revoked key | 401 | 401 | blocked |
| 4 | team-a claims to be team-b | 403 | 403 | blocked |
| 5 | Broken JSON | 400 | 400 | blocked |
| 6 | A 20 MB request | 413 | 413 | blocked |
| 7 | A negative answer length | 400 | 400 | blocked |
| 8 | The Console without a key | 401 | 401 | blocked |
| 9 | A null byte in the Console's address | 400 | 400 | blocked |
| 10 | 12 requests of team-a at once, 4 of team-b | team-a: some 429, team-b: all 200 | team-a: 4 times 200, 8 times 429. team-b: 4 times 200 | blocked |
| 11 | `max_tokens: 500` with a ceiling of 64 | 400 | 400, "max_tokens may be at most 64" | blocked |
| 12 | A claimed priority of -10 | 400 | 400 | blocked |
| 13 | 500 answers from one request | 400 | 400 | blocked |
| 14 | team-b's figures with team-a's Console key | no `team-b`, no 77777 | 200 with team-a's figures only | blocked |
| 15 | `max_completion_tokens: 500`, with and without `max_tokens` | at most 64 tokens | 2 and 8 tokens | **no result** |
| 16 | The old Console session after signing out | 401 | 401, but no cookie was sent | **no result** |

Why 15 says nothing: the fake vLLM of this target ignores `max_completion_tokens`, so it would have answered the same without the repair. The repair itself is shown by the [DGX rerun](security_dgx_rerun.json) and by the scripted runs. Attack 16 is covered by the scripted runs only.
