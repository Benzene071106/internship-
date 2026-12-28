# Phase 1 security: recorded attack run, rules written first

Written on 2026-12-28, before the first run of [`tests/attack_stack.py`](../../tests/attack_stack.py). This is **our own testing**, by the authors of the code. It is not a penetration test and not an independent review.

## What is attacked

The TLS deployment in [`monitoring/deploy`](../../monitoring/deploy/README.md), with sign-in on, from outside: nginx, Gateway and Console in their containers, reached over `https://localhost:18443` like a client would. vLLM, Prometheus and the identity provider are stand-ins. The vLLM stand-in reads the output caps as vLLM 0.11.1 does.

Commit under test: main at `05b2baf`.

## Known before the run

The DGX security test of 2026-12-28 passed 16 of 17 checks. The failed one is "a completion with a chat's cap": 1 token came back, 12 were expected. vLLM's source explains it: `get_max_tokens` in `vllm/entrypoints/utils.py` prefers `max_completion_tokens` on `/v1/completions` too, because the request model keeps unknown fields. The Gateway reads only `max_tokens` there. So I expect the reverse request, a small `max_tokens` with a large `max_completion_tokens`, to get past the output ceiling and the token reservation. The two attacks named `cap-*` test this and should fail on main.

## Rules

1. Every attack has its allowed outcomes in the script. An attack counts as **blocked** only if the status is one of them and, for the Gateway, nothing reached the vLLM stand-in.
2. The controls (honest requests of the same kind) must all succeed. If one does not, the run is INVALID and shows nothing.
3. No answer may have a 5xx status, a stack trace, a file path or another tenant's name.
4. After the attacks, the logs, the audit files and all recorded answers are searched for every key and token used, and for their SHA-256. One hit is a failure.
5. **PASS** needs every attack blocked, every control good and rules 3 and 4 met. Anything else is **FAIL**, and the failures stay listed.
6. Every run is reported, also those that fail or are broken by a mistake in the script. A changed expectation is named with its reason.
7. If a defence is repaired, the same script runs again on the repaired commit. Both results are published.

## How an item of the brief counts

| Mark | Meaning | Weight |
|---|---|---:|
| Yes | A recorded run at a named commit exercises the item in the deployed stack or in CI, with its raw output kept, and no part of the brief's text is left out | 1 |
| Partly | Recorded, but a part the brief asks for is missing, or it ran only inside the test process | 0.5 |
| No | Nothing recorded, or an unresolved critical finding | 0 |

Phase 1 "proven" is the sum over the 18 items divided by 18. The earlier 78% was an estimate, so the two numbers are not comparable. An outside review is not one of the 18 items. It is reported beside the number, never inside it.

## Changes after run 1

Run 1 is kept as [`security_phase1_run1.json`](security_phase1_run1.json). The script then changed in four places, before run 2:

- "no key in any answer" failed by a mistake of the script: it searched its own copy of the address, which holds the key of the attack "the key in the address". It now searches only what the server answered.
- The planted cookie now has the Console's real cookie name. Run 1 used a wrong one, which made that attack too weak.
- The `cap-*` attacks now measure the harm itself: tokens made by vLLM must stay within the ceiling, whether the request is refused or answered. Run 1 fails under this rule too (512 tokens, ceiling 64).
- `cap-null` is new: the same attack with `max_tokens: null`.

Run 2 was meant to attack the Gateway of main again. By my mistake the repair was already in the working folder, not yet committed (its file lists it under `changed_files`), so run 2 is a run of the repaired Gateway. Run 3 attacks the Gateway of main with the new script. Run 4 attacks the committed repair.

After run 4, one text was removed from each of the four result files: the attack "one character changed" had recorded a key that differed from a real one only in its last character. Those keys existed for about 30 seconds in a stack on one machine. The script now hides such a key too. No result changed. The four old lines stay in the Git history and are named in `.gitleaksignore`.

## Added before run 5

The same rules hold. The script now also attacks the browser sign-in (1.2), and counts whether 12 accepted and 12 refused requests each leave a line in the audit log (1.12). For that the stack runs with the new switch `OPS_AUDIT_EVERY=1`, which is off by default. `/login/oidc` left the list of open doors, because browser sign-in is now on and that page has to answer.

Counting rule for repairs: an item whose evidence needs code that is not on main yet stays at "Partly" until the merge. This holds for 1.11, 1.12 and 1.17.
