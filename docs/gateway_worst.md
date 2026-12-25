# The Gateway in the worst case: plan

**Written before the run. Not run yet.** The worst-case test floods, kills and restarts vLLM. At the same time, [this part](../stress/gateway_worst.py) attacks a Gateway in front of that vLLM. It asks whether the Gateway keeps its promises when the server behind it does not.

```bash
python3 -m stress.gateway_worst --base URL --model NAME --seconds N --out DIR
```

It starts its own Gateway with sign-in, limits, fair queue and the filter for request fields. **It never stops vLLM**, and it expects vLLM to disappear and come back at the same address. It ends at most 3 minutes after the N seconds. `DIR/result.json` is written only when the attack ran to its end. Use at least 600 seconds.

## Attack, every second

| Who | What |
|---|---|
| Steady tenant | 2 valid requests; one in five hangs up in the middle of the answer |
| Signed-in user | a valid token of an identity provider, every 2 seconds (needs PyJWT) |
| Narrow tenant | 8 at once every 2 seconds, although only 2 answers may run |
| Rate tenant | 2, although 30 per minute are allowed |
| Spender | 2, with a budget of 2000 tokens per day |
| Stranger | no key, a wrong key, one letter changed, the stored hash as a key, the wrong scheme, a revoked key, a forged token |
| Impostor | a valid key and another tenant's name |
| Harmful request | 17 kinds, in turn, that crash or corrupt vLLM 0.11.1 |

At the end the Gateway, not vLLM, is killed and started again. The spender must still be over budget.

## Pass marks

Every one of these must be **zero**:

| Violation | |
|---|---|
| Stranger without 401, impostor without 403, harmful request without 400 | at any moment, also while vLLM is dead |
| Valid request refused as invalid, or steady tenant refused with 429 | |
| Request without an answer after 150 seconds | the Gateway's own limit is 120 |
| Valid request with a status other than 200, 429, 502, 503 or 504, or with no answer at all | |
| Wrong charge | a complete answer: exactly the tokens the client saw. Cut off: at least those, at most the cap. Failed: nothing |
| More than 2 answers running for the narrow tenant | from the Gateway's log |
| More requests than the rate allows | 30, plus 30 per minute |
| Budget exceeded by more than one request | or forgotten after the restart |
| Anything still counted as in flight or waiting 10 seconds after the end | |
| Broken audit log, a key in any file, or the Gateway stopping by itself | |

**INVALID** if fewer than 100 requests were served, fewer than 200 attacks were sent, or the budget was never reached (the first two scale down below 300 seconds). A violation still counts as FAIL.

502, 503, 504 and 429 are correct answers of an overloaded system, so their number is reported and not judged. Speed is not judged either. A PASS says nothing about attacks that are not in the table.

`--rehearse` runs everything against a stand-in for vLLM, which it kills and restarts itself. A rehearsal is never judged.
