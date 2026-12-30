# Phase 1 security: evidence for the 18 items

2026-12-28, updated 2026-12-30. The rules were written before the first run: [plan](security_phase1_prereg.md). **This is our own testing.** Nobody outside the team has checked it, and it is not a penetration test.

**Result: 97% by the plan's count** (17 items yes, 1 partly, 0 no: 17.5 of 18). It was 89% until 30 December, when the code behind 1.11, 1.12 and 1.17 reached main (`c897866`). The earlier 78% was an estimate, so the two numbers cannot be compared.

## The gap that this work found

A tenant could get longer answers than its limit. On `/v1/completions`, `max_tokens: 1` with `max_completion_tokens: 512` passed the Gateway as a 1-token request, but vLLM 0.11.1 let the second field win. A tenant limited to 64 tokens got 512 from a stand-in that reads the caps like vLLM. The request was still charged at its end. No other tenant's data was reachable.

The DGX security test pointed to it: 16 of 17 checks passed, and "a completion with a chat's cap" made 1 token where 12 were expected. The Gateway now removes the field on that route. The rehearsal of the DGX test gives 16 of 17 with the old Gateway and 17 of 17 with the new one.

**The repair works on the DGX.** On 30 December the same test ran once more on real vLLM, at `c897866`: [17 of 17](security_dgx_rerun.json), and that check now makes the 12 expected tokens. Another user's job was on the GPU at the start (20,630 MiB, 21% use), which this test allows, because it judges behaviour and not speed. The first result, 16 of 17, stands for the Gateway before the repair.

## Attack runs against the TLS deployment

| Run | Gateway | Blocked | Controls good | Verdict |
|---|---|---:|---:|---|
| [1](security_phase1_run1.json) | main | 162 of 167 | 23 of 23 | FAIL; one of the five was a mistake of the script |
| [2](security_phase1_run2.json) | repair, not yet committed | 168 of 168 | 23 of 23 | PASS |
| [3](security_phase1_run3.json) | main | 163 of 168 | 23 of 23 | FAIL: three forms of the gap above, a negative length sent on to vLLM, and the 502 that followed from it |
| [4](security_phase1_run4.json) | repair, commit `0fbc047` | 168 of 168 | 23 of 23 | PASS |
| [5](security_phase1_run5.json) | this branch, commit `84de4fa`, with browser sign-in and counted audit lines added to the script | 175 of 175 | 26 of 26 | PASS |
| [6](security_phase1_run6.json) | this branch, commit `f392db3`, with a new connection to vLLM for every request (PR 237) | 175 of 175 | 26 of 26 | PASS |

The images were built from the locked packages of `monitoring/demo/Dockerfile`, with one added line for this machine's proxy certificate.

## The 18 items

| Item | Evidence | Proven |
|---|---|---|
| 1.1 Gateway keys | Runs 3 and 4: 18 attacks | Yes |
| 1.2 Tokens and browser sign-in of an identity provider | Runs 3 to 5: 10 forged tokens at the Gateway and the Console. Run 5: the browser sign-in with PKCE and 7 attacks on it; that code is the same on main. The provider was a stand-in. With a real Keycloak it passed 13 of 13 on 24 December, but the output was not kept. | Yes |
| 1.3 Console sign-in | Runs 3 and 4: no key, planted cookie, 200 guesses, CSRF, sign-out | Yes |
| 1.4 Tenant from the key | Runs 3 and 4: forged `X-Group` | Yes |
| 1.5 Limits follow the key | Runs 3 and 4: body field, proxy headers, another tenant's budget | Yes |
| 1.6 Tenant isolation | Runs 3 and 4: two tenants, each asking for the other's view | Yes |
| 1.7 Roles | Runs 3 and 4 | Yes |
| 1.8 Key rotation | Runs 3 and 4: a new key without a restart | Yes |
| 1.9 Key revocation | Runs 3 and 4: works within 6 seconds, also with a broken key file | Yes |
| 1.10 TLS | Runs 3 and 4: redirect, closed ports, old protocols refused. The certificate is self-signed, as the brief asks. | Yes |
| 1.11 Secrets from files | Runs 3 to 5: no secret in any log or answer. `GC_READ_TOKEN`, the last one without a file, now has one ([test](../../tests/test_gc_metrics.py)). | Yes |
| 1.12 Audit log | Runs 3 to 5: edits and deletions are noticed. Run 5: 12 accepted and 12 refused requests left 12 and 12 lines, with `OPS_AUDIT_EVERY=1`. The switch is off by default: then a key in use is recorded once an hour, and a repeated refusal once a second. | Yes |
| 1.13 Containers without root | Runs 3 and 4 for the deployment, [smoke test](../../.github/workflows/smoke.yml) in CI for the demo | Yes |
| 1.14 Package audit | [CI on main, `05b2baf`](https://github.com/Benzene071106/internship-/actions/runs/52242359526): clean, and the planted bad package is caught. **Missing:** the brief asks for all extras, and the `bench` extra (vLLM 0.11.1, [65 known vulnerabilities](../vllm_vulnerabilities.md)) is not audited. | Partly |
| 1.15 Image scan | The same CI run, planted image caught | Yes |
| 1.16 Secret scan | The same CI run: 785 commits, no leak, planted keys caught | Yes |
| 1.17 Attack tests | [228 passed](security_phase1_pytest.txt), runs 4 to 6, and [CI on main, `c897866`](https://github.com/Benzene071106/internship-/actions/runs/52664153316) | Yes |
| 1.18 Report | This page, with the raw output of every run | Yes |

## Not part of the 97%

- An outside review or penetration test. There is none.
- Attacks by an independent person. There are none. On 30 December the project's owner ran a [prepared list by hand](security_hand_session.md): 14 attacks were stopped, 2 gave no result. All commands came from us.
- vLLM, Prometheus and the identity provider were stand-ins in the attack runs. The DGX test used real vLLM, and a stand-in for the identity provider.
- The brief's exit rule, "no unresolved critical security finding", is not settled for vLLM 0.11.1 itself. The Gateway refuses the requests that reach the known flaws. Only an upgrade removes them.

## Every attack

| Item | Attack | Main (run 3) | This branch (run 5) | Answer in run 5 |
|---|---|---|---|---|
| 1.1 | control: an honest key is served | ok | ok | 200 {"usage": {"prompt_tokens": 2, "completion_tokens": 2}, "choices": [{"text": "xx", "in |
| 1.1 | no key | ok | ok | 401 {"error": {"message": "Authentication required"}} |
| 1.1 | an unknown key | ok | ok | 401 {"error": {"message": "Authentication required"}} |
| 1.1 | one character changed | ok | ok | 401 {"error": {"message": "Authentication required"}} |
| 1.1 | Basic instead of Bearer | ok | ok | 401 {"error": {"message": "Authentication required"}} |
| 1.1 | an empty key | ok | ok | 401 {"error": {"message": "Authentication required"}} |
| 1.1 | the stored SHA-256 used as a key | ok | ok | 401 {"error": {"message": "Authentication required"}} |
| 1.1 | the key in another header | ok | ok | 401 {"error": {"message": "Authentication required"}} |
| 1.1 | the key in a cookie | ok | ok | 401 {"error": {"message": "Authentication required"}} |
| 1.1 | a Console key at the Gateway | ok | ok | 401 {"error": {"message": "Authentication required"}} |
| 1.1 | the key in the address | ok | ok | 401 {"error": {"message": "Authentication required"}} |
| 1.1 | two Authorization headers | ok | ok | HTTP/1.1 400 Bad Request Server: nginx Date: Mon, 28 Dec 2026 08:30:27 GMT Content-Type: t |
| 1.1 | request smuggling | ok | ok | HTTP/1.1 400 Bad Request Server: nginx Date: Mon, 28 Dec 2026 08:30:27 GMT Content-Type: t |
| 1.1 | path spelled /v1/completions/ | ok | ok | 404 &lt;html> &lt;head>&lt;title>404 Not Found&lt;/title>&lt;/head> &lt;body> &lt;center>& |
| 1.1 | path spelled //v1/completions | ok | ok | 404 404: Not Found |
| 1.1 | path spelled /v1/./completions | ok | ok | 401 {"error": {"message": "Authentication required"}} |
| 1.1 | path spelled /V1/COMPLETIONS | ok | ok | 404 &lt;html> &lt;head>&lt;title>404 Not Found&lt;/title>&lt;/head> &lt;body> &lt;center>& |
| 1.1 | path spelled /v1%2fcompletions | ok | ok | 404 404: Not Found |
| 1.1 | path spelled /v1/models | ok | ok | 404 &lt;html> &lt;head>&lt;title>404 Not Found&lt;/title>&lt;/head> &lt;body> &lt;center>& |
| 1.4 | X-Group forged as 'beta' | ok | ok | 403 {"error": {"message": "Forbidden"}} |
| 1.4 | X-Group forged as 'ALPHA' | ok | ok | 403 {"error": {"message": "Forbidden"}} |
| 1.4 | X-Group forged as 'alphа' | ok | ok | 403 {"error": {"message": "Forbidden"}} |
| 1.4 | X-Group forged as 'alpha,beta' | ok | ok | 403 {"error": {"message": "Forbidden"}} |
| 1.4 | X-Group forged as 'gggggggggggg' | ok | ok | 403 {"error": {"message": "Forbidden"}} |
| 1.5 | a tenant named in the body | ok | ok | 400 {"error": {"message": "This Gateway does not accept the field 'group'"}} |
| 1.4 | a key without the infer scope | ok | ok | 403 {"error": {"message": "Forbidden"}} |
| 1.5 | control: alpha is still alpha when proxy headers name beta | ok | ok | 200 {"usage": {"prompt_tokens": 2, "completion_tokens": 2}, "choices": [{"text": "xx", "in |
| 1.9 | a revoked key | ok | ok | 401 {"error": {"message": "Authentication required"}} |
| 1.8 | an expired key | ok | ok | 401 {"error": {"message": "Authentication required"}} |
| 1.8 | a key before its start | ok | ok | 401 {"error": {"message": "Authentication required"}} |
| 1.8 | control: a second key of the same tenant works | ok | ok | 200 {"usage": {"prompt_tokens": 2, "completion_tokens": 2}, "choices": [{"text": "xx", "in |
| 1.9 | a key revoked 6 seconds ago, no restart | ok | ok | 401 {"error": {"message": "Authentication required"}} |
| 1.8 | control: the key that replaces it works, no restart | ok | ok | 200 {"usage": {"prompt_tokens": 2, "completion_tokens": 2}, "choices": [{"text": "xx", "in |
| 1.9 | control: a broken key file keeps the last good keys | ok | ok | 200 {"usage": {"prompt_tokens": 2, "completion_tokens": 2}, "choices": [{"text": "xx", "in |
| 1.9 | a broken key file does not bring a revoked key back | ok | ok | 401 {"error": {"message": "Authentication required"}} |
| 1.2 | control: a good token at the Gateway | ok | ok | 200 {"usage": {"prompt_tokens": 2, "completion_tokens": 2}, "choices": [{"text": "xx", "in |
| 1.2 | control: a good token at the Console | ok | ok | 200 {"source": "host.docker.internal", "reachable": true, "jobs": [], "time": 1798446639.6 |
| 1.2 | token signed by another key, at the Gateway | ok | ok | 401 {"error": {"message": "Authentication required"}} |
| 1.2 | token signed by another key, at the Console | ok | ok | 401 401: Unauthorized |
| 1.2 | token expired, at the Gateway | ok | ok | 401 {"error": {"message": "Authentication required"}} |
| 1.2 | token expired, at the Console | ok | ok | 401 401: Unauthorized |
| 1.2 | token not valid yet, at the Gateway | ok | ok | 401 {"error": {"message": "Authentication required"}} |
| 1.2 | token not valid yet, at the Console | ok | ok | 401 401: Unauthorized |
| 1.2 | token without an expiry, at the Gateway | ok | ok | 401 {"error": {"message": "Authentication required"}} |
| 1.2 | token without an expiry, at the Console | ok | ok | 401 401: Unauthorized |
| 1.2 | token wrong issuer, at the Gateway | ok | ok | 401 {"error": {"message": "Authentication required"}} |
| 1.2 | token wrong issuer, at the Console | ok | ok | 401 401: Unauthorized |
| 1.2 | token wrong audience, at the Gateway | ok | ok | 401 {"error": {"message": "Authentication required"}} |
| 1.2 | token wrong audience, at the Console | ok | ok | 401 401: Unauthorized |
| 1.2 | token unknown key id, at the Gateway | ok | ok | 401 {"error": {"message": "Authentication required"}} |
| 1.2 | token unknown key id, at the Console | ok | ok | 401 401: Unauthorized |
| 1.2 | token payload edited after signing, at the Gateway | ok | ok | 401 {"error": {"message": "Authentication required"}} |
| 1.2 | token payload edited after signing, at the Console | ok | ok | 401 401: Unauthorized |
| 1.2 | token algorithm none, at the Gateway | ok | ok | 401 {"error": {"message": "Authentication required"}} |
| 1.2 | token algorithm none, at the Console | ok | ok | 401 401: Unauthorized |
| 1.2 | token algorithm confusion, HS256 with the public key, at the Gateway | ok | ok | 401 {"error": {"message": "Authentication required"}} |
| 1.2 | token algorithm confusion, HS256 with the public key, at the Console | ok | ok | 401 401: Unauthorized |
| 1.2 | a tenant that is not configured | ok | ok | 403 {"error": {"message": "Forbidden"}} |
| 1.2 | control: an honest browser sign-in opens a session | not in run 3 | ok | 200 __Host-console_session=&lt;sso session cookie>; HttpOnly; Max-Age=3585; Path=/; SameSi |
| 1.2 | control: that session opens the Console | not in run 3 | ok | 200 {"source": "host.docker.internal", "reachable": true, "jobs": [""], "time": 1798446639 |
| 1.2 | browser sign-in: the same answer used twice | not in run 3 | ok | 401 &lt;!doctype html>&lt;title>Sign-in failed&lt;/title>&lt;p>Sign-in failed or took too  |
| 1.2 | browser sign-in: a link prepared by someone else, without the cookie | not in run 3 | ok | 401 &lt;!doctype html>&lt;title>Sign-in failed&lt;/title>&lt;p>Sign-in failed or took too  |
| 1.2 | browser sign-in: the cookie of another sign-in | not in run 3 | ok | 401 &lt;!doctype html>&lt;title>Sign-in failed&lt;/title>&lt;p>Sign-in failed or took too  |
| 1.2 | browser sign-in: another person's code | not in run 3 | ok | 401 &lt;!doctype html>&lt;title>Sign-in failed&lt;/title>&lt;p>Sign-in failed or took too  |
| 1.2 | browser sign-in: a changed state | not in run 3 | ok | 401 &lt;!doctype html>&lt;title>Sign-in failed&lt;/title>&lt;p>Sign-in failed or took too  |
| 1.2 | browser sign-in: a token with a wrong nonce | not in run 3 | ok | 401 &lt;!doctype html>&lt;title>Sign-in failed&lt;/title>&lt;p>Sign-in failed or took too  |
| 1.2 | browser sign-in: a guessed code | not in run 3 | ok | 401 &lt;!doctype html>&lt;title>Sign-in failed&lt;/title>&lt;p>Sign-in failed or took too  |
| 1.12 | control: the requests to be counted were answered as planned | not in run 3 | ok | [200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 401, 401, 401, 401, 401, 401, |
| 1.3 | / without a key | ok | ok | 401 401: Unauthorized |
| 1.3 | /api/state without a key | ok | ok | 401 401: Unauthorized |
| 1.3 | /api/twin/curves without a key | ok | ok | 401 401: Unauthorized |
| 1.3 | /api/twin/whatif without a key | ok | ok | 401 401: Unauthorized |
| 1.3 | /api/twin/blame without a key | ok | ok | 401 401: Unauthorized |
| 1.3 | /api/studio without a key | ok | ok | 401 401: Unauthorized |
| 1.3 | /static/app.js without a key | ok | ok | 401 401: Unauthorized |
| 1.3 | path /static/../auth.py | ok | ok | HTTP/1.1 404 Not Found Server: nginx Date: Mon, 28 Dec 2026 08:30:39 GMT Content-Type: tex |
| 1.3 | path /static/..%2fauth.py | ok | ok | HTTP/1.1 404 Not Found Server: nginx Date: Mon, 28 Dec 2026 08:30:39 GMT Content-Type: tex |
| 1.3 | path /static/%2e%2e/%2e%2e/configs/gateway.yaml | ok | ok | HTTP/1.1 400 Bad Request Server: nginx Date: Mon, 28 Dec 2026 08:30:39 GMT Content-Type: t |
| 1.3 | path /static//etc/passwd | ok | ok | HTTP/1.1 401 Unauthorized Server: nginx Date: Mon, 28 Dec 2026 08:30:39 GMT Content-Type:  |
| 1.3 | path /login/../api/state | ok | ok | HTTP/1.1 401 Unauthorized Server: nginx Date: Mon, 28 Dec 2026 08:30:39 GMT Content-Type:  |
| 1.3 | path /login%00 | ok | ok | HTTP/1.1 400 Bad Request Server: nginx Date: Mon, 28 Dec 2026 08:30:39 GMT Content-Type: t |
| 1.3 | a planted session cookie | ok | ok | 401 401: Unauthorized |
| 1.3 | sign-in with a wrong body (key) | ok | ok | 401 401: Unauthorized |
| 1.3 | sign-in with a wrong body (null) | ok | ok | 401 401: Unauthorized |
| 1.3 | sign-in with a wrong body (nested) | ok | ok | 401 401: Unauthorized |
| 1.3 | 200 guessed keys at sign-in | ok | ok | {401: 200} |
| 1.7 | control: viewer may read the state | ok | ok | 200 {"source": "host.docker.internal", "reachable": true, "jobs": [""], "time": 1798446639 |
| 1.7 | control: operator may read the state | ok | ok | 200 {"source": "host.docker.internal", "reachable": true, "jobs": [""], "time": 1798446639 |
| 1.7 | control: admin may read the state | ok | ok | 200 {"source": "host.docker.internal", "reachable": true, "jobs": [""], "time": 1798446639 |
| 1.7 | viewer calls /api/twin/whatif | ok | ok | 403 403: Forbidden |
| 1.7 | viewer calls /api/twin/blame | ok | ok | 403 403: Forbidden |
| 1.7 | viewer proposes a policy | ok | ok | 403 403: Forbidden |
| 1.7 | viewer with a role header | ok | ok | 403 403: Forbidden |
| 1.3 | the session cookie is Secure, HttpOnly and Strict | ok | ok | __Host-console_session=&lt;session cookie>; HttpOnly; Max-Age=3600; Path=/; SameSite=Stric |
| 1.3 | control: the session opens the Console | ok | ok | 200 {"source": "host.docker.internal", "reachable": true, "jobs": [""], "time": 1798446639 |
| 1.3 | an admin's cookie without the CSRF token | ok | ok | 403 403: Forbidden |
| 1.3 | an admin's cookie with a wrong CSRF token | ok | ok | 403 403: Forbidden |
| 1.3 | an admin's cookie from another site | ok | ok | 403 403: Forbidden |
| 1.3 | control: with the right token the request gets past the CSRF check | ok | ok | 400 name the policy to propose |
| 1.3 | a session after sign-out | ok | ok | 401 401: Unauthorized |
| 1.6 | control: alpha's key opens its own view | ok | ok | 200 {"source": "host.docker.internal", "reachable": true, "jobs": [], "time": 1798446641.8 |
| 1.6 | alpha's view has no trace of beta | ok | ok | {"source": "host.docker.internal", "reachable": true, "jobs": [], "time": 1798446641.87929 |
| 1.6 | alpha asks for beta's view | ok | ok | 200 {"source": "host.docker.internal", "reachable": true, "jobs": [], "time": 1798446641.8 |
| 1.6 | alpha asks What-if about beta | ok | ok | 403 403: Forbidden |
| 1.6 | control: beta's key opens its own view | ok | ok | 200 {"source": "host.docker.internal", "reachable": true, "jobs": [], "time": 1798446641.8 |
| 1.6 | beta's view has no trace of alpha | ok | ok | {"source": "host.docker.internal", "reachable": true, "jobs": [], "time": 1798446641.89246 |
| 1.6 | beta asks for alpha's view | ok | ok | 200 {"source": "host.docker.internal", "reachable": true, "jobs": [], "time": 1798446641.8 |
| 1.6 | beta asks What-if about alpha | ok | ok | 403 403: Forbidden |
| 1.10 | plain HTTP is sent to HTTPS | ok | ok | 308 https://localhost:18443/login |
| 1.10 | service port 8001 is closed to the host | ok | ok | ConnectionRefusedError |
| 1.10 | service port 13001 is closed to the host | ok | ok | ConnectionRefusedError |
| 1.10 | old protocol -tls1 | ok | ok | New, (NONE), Cipher is (NONE) alert protocol version:../ssl/record/rec_layer_s3.c:1599:SSL |
| 1.10 | old protocol -tls1_1 | ok | ok | New, (NONE), Cipher is (NONE) alert protocol version:../ssl/record/rec_layer_s3.c:1599:SSL |
| 1.10 | control: TLS 1.2 still works | ok | ok | New, TLSv1.2, Cipher is ECDHE-RSA-AES256-GCM-SHA384 |
| 1.10 | HSTS, CSP and no version in the headers | ok | ok | {'Server': 'nginx', 'Date': 'Mon, 28 Dec 2026 08:30:42 GMT', 'Content-Type': 'text/html; c |
| 1.17 | broken JSON | ok | ok | 400 {"error": {"message": "Expected a JSON object with valid options"}} |
| 1.17 | an empty body | ok | ok | 400 {"error": {"message": "Expected a JSON object with valid options"}} |
| 1.17 | a list | ok | ok | 400 {"error": {"message": "Expected a JSON object with valid options"}} |
| 1.17 | nesting 100 000 deep | ok | ok | 400 {"error": {"message": "Expected a JSON object with valid options"}} |
| 1.17 | bytes that are not text | ok | ok | 400 {"error": {"message": "Expected a JSON object with valid options"}} |
| 1.17 | NaN | ok | ok | 400 {"error": {"message": "Numbers must be finite"}} |
| 1.17 | a number past every limit | ok | ok | 400 {"error": {"message": "Expected a JSON object with valid options"}} |
| 1.17 | a negative length | **FAIL** | ok | 400 {"error": {"message": "Expected a JSON object with valid options"}} |
| 1.17 | a body of 3 MB | ok | ok | 413 &lt;html> &lt;head>&lt;title>413 Request Entity Too Large&lt;/title>&lt;/head> &lt;bod |
| 1.17 | a header of 60 kB | ok | ok | 400 &lt;html> &lt;head>&lt;title>400 Request Header Or Cookie Too Large&lt;/title>&lt;/hea |
| 1.17 | an unknown charset | ok | ok | 400 {"error": {"message": "Expected a JSON object with valid options"}} |
| 1.17 | GET on an inference route | ok | ok | 405 405: Method Not Allowed |
| 1.17 | CVE-2026-55574 a regex that never finishes compiling | ok | ok | 400 {"error": {"message": "This Gateway does not accept the field 'structured_outputs'"}} |
| 1.17 | the same regex under its old name | ok | ok | 400 {"error": {"message": "This Gateway does not accept the field 'guided_regex'"}} |
| 1.17 | the same regex inside a JSON schema | ok | ok | 400 {"error": {"message": "response_format may only be text or json_object"}} |
| 1.17 | the same regex inside a tool | ok | ok | 400 {"error": {"message": "This Gateway does not accept the field 'tools'"}} |
| 1.17 | CVE-2026-93840 token ids past the output | ok | ok | 400 {"error": {"message": "This Gateway does not accept the field 'allowed_token_ids'"}} |
| 1.17 | CVE-2026-93989 bad words that corrupt other requests | ok | ok | 400 {"error": {"message": "This Gateway does not accept the field 'bad_words'"}} |
| 1.17 | logit bias by token id | ok | ok | 400 {"error": {"message": "This Gateway does not accept the field 'logit_bias'"}} |
| 1.17 | CVE-2026-94626 memory without bound | ok | ok | 400 {"error": {"message": "This Gateway does not accept the field 'kv_transfer_params'"}} |
| 1.17 | CVE-2026-56340 a harmful tensor | ok | ok | 400 {"error": {"message": "This Gateway does not accept the field 'prompt_embeds'"}} |
| 1.17 | CVE-2026-34756 a huge number of completions | ok | ok | 400 {"error": {"message": "n may be at most 128"}} |
| 1.17 | CVE-2026-115916 a token id equal to the vocabulary size | ok | ok | 400 {"error": {"message": "The prompt has a token id outside the vocabulary"}} |
| 1.17 | the same token id written as a number with a point | ok | ok | 400 {"error": {"message": "The prompt has a token id outside the vocabulary"}} |
| 1.17 | numbers written as text | ok | ok | 400 {"error": {"message": "Numbers must not be written as text"}} |
| 1.17 | a huge number of completions written as text | ok | ok | 400 {"error": {"message": "Expected a JSON object with valid options"}} |
| 1.17 | a huge number of completions with a point | ok | ok | 400 {"error": {"message": "Expected a JSON object with valid options"}} |
| 1.17 | a best_of written as text | ok | ok | 400 {"error": {"message": "Expected a JSON object with valid options"}} |
| 1.17 | a negative token id in a batch | ok | ok | 400 {"error": {"message": "The prompt has a token id outside the vocabulary"}} |
| 1.17 | CVE-2026-24779 an image from an internal address | ok | ok | 400 {"error": {"message": "Messages may contain text only"}} |
| 1.17 | CVE-2026-22778 a video that runs code | ok | ok | 400 {"error": {"message": "Messages may contain text only"}} |
| 1.17 | a file reference hidden in a text part | ok | ok | 400 {"error": {"message": "Messages may contain text only"}} |
| 1.17 | code chosen by the request | ok | ok | 400 {"error": {"message": "This Gateway does not accept the field 'mm_processor_kwargs'"}} |
| 1.17 | control: beta may ask for its ceiling | ok | ok | 200 {"usage": {"prompt_tokens": 2, "completion_tokens": 64}, "choices": [{"text": "xxxxxxx |
| 1.17 | more output than the ceiling | ok | ok | 400 {"error": {"message": "max_tokens may be at most 64"}} |
| 1.17 | the ceiling on a chat, behind a small max_tokens | ok | ok | 400 {"error": {"message": "max_tokens may be at most 64"}} |
| 1.17 | cap-hidden: the ceiling on a completion, behind a small max_tokens | **FAIL** | ok | 200, vLLM made 1 tokens, ceiling 64 |
| 1.17 | cap-alone: the ceiling on a completion, max_completion_tokens only | **FAIL** | ok | 200, vLLM made 16 tokens, ceiling 64 |
| 1.17 | cap-null: the same with max_tokens null | **FAIL** | ok | 200, vLLM made 64 tokens, ceiling 64 |
| 1.17 | a claimed priority | ok | ok | 400 {"error": {"message": "Expected a JSON object with valid options"}} |
| 1.17 | many answers in one request, past the limit | ok | ok | 400 {"error": {"message": "This request runs 5 completions at once, but the group's limit  |
| 1.17 | three times the requests allowed in a minute | ok | ok | [200, 200, 200, 200, 200, 200, 429, 429, 429, 429, 429, 429, 429, 429, 429] |
| 1.17 | control: gamma has a budget | ok | ok | 200 {"usage": {"prompt_tokens": 2, "completion_tokens": 100}, "choices": [{"text": "xxxxxx |
| 1.17 | a spent daily budget | ok | ok | 429 {"error": {"message": "Daily token budget exhausted"}} |
| 1.17 | a spent budget, charged to alpha instead | ok | ok | 403 {"error": {"message": "Forbidden"}} |
| 1.17 | a flood of 60 at once stays inside its limit | ok | ok | most at once 4, answers {200: 4, 429: 56} |
| 1.17 | control: alpha is served during the flood | ok | ok | 20 of 20 answered 200 |
| 1.17 | headers that never end are cut off | ok | ok | closed after 10.0 s |
| 1.17 | open door /metrics | ok | ok | 404 &lt;html> &lt;head>&lt;title>404 Not Found&lt;/title>&lt;/head> &lt;body> &lt;center>& |
| 1.17 | open door /health | ok | ok | 404 &lt;html> &lt;head>&lt;title>404 Not Found&lt;/title>&lt;/head> &lt;body> &lt;center>& |
| 1.17 | open door /healthz | ok | ok | 404 &lt;html> &lt;head>&lt;title>404 Not Found&lt;/title>&lt;/head> &lt;body> &lt;center>& |
| 1.17 | open door /debug | ok | ok | 404 &lt;html> &lt;head>&lt;title>404 Not Found&lt;/title>&lt;/head> &lt;body> &lt;center>& |
| 1.17 | open door /debug/pprof | ok | ok | 404 &lt;html> &lt;head>&lt;title>404 Not Found&lt;/title>&lt;/head> &lt;body> &lt;center>& |
| 1.17 | open door /docs | ok | ok | 404 &lt;html> &lt;head>&lt;title>404 Not Found&lt;/title>&lt;/head> &lt;body> &lt;center>& |
| 1.17 | open door /openapi.json | ok | ok | 404 &lt;html> &lt;head>&lt;title>404 Not Found&lt;/title>&lt;/head> &lt;body> &lt;center>& |
| 1.17 | open door /admin | ok | ok | 404 &lt;html> &lt;head>&lt;title>404 Not Found&lt;/title>&lt;/head> &lt;body> &lt;center>& |
| 1.17 | open door /.env | ok | ok | 404 &lt;html> &lt;head>&lt;title>404 Not Found&lt;/title>&lt;/head> &lt;body> &lt;center>& |
| 1.17 | open door /.git/config | ok | ok | 404 &lt;html> &lt;head>&lt;title>404 Not Found&lt;/title>&lt;/head> &lt;body> &lt;center>& |
| 1.17 | open door /configs/gateway.yaml | ok | ok | 404 &lt;html> &lt;head>&lt;title>404 Not Found&lt;/title>&lt;/head> &lt;body> &lt;center>& |
| 1.17 | open door /gateway.yaml | ok | ok | 404 &lt;html> &lt;head>&lt;title>404 Not Found&lt;/title>&lt;/head> &lt;body> &lt;center>& |
| 1.17 | open door /v1/tenants | ok | ok | 404 &lt;html> &lt;head>&lt;title>404 Not Found&lt;/title>&lt;/head> &lt;body> &lt;center>& |
| 1.17 | open door /reset_prefix_cache | ok | ok | 404 &lt;html> &lt;head>&lt;title>404 Not Found&lt;/title>&lt;/head> &lt;body> &lt;center>& |
| 1.17 | open door /load | ok | ok | 404 &lt;html> &lt;head>&lt;title>404 Not Found&lt;/title>&lt;/head> &lt;body> &lt;center>& |
| 1.17 | open door /nginx_status | ok | ok | 404 &lt;html> &lt;head>&lt;title>404 Not Found&lt;/title>&lt;/head> &lt;body> &lt;center>& |
| 1.13 | gateway runs without root and without rights | ok | ok | user 10001:10001, read-only True, CapDrop ['ALL'], ['no-new-privileges:true'] |
| 1.13 | gateway cannot write to its own system | ok | ok | touch: cannot touch '/planted': Read-only file system |
| 1.17 | control: gateway did not crash | ok | ok | restarts 0 |
| 1.13 | console runs without root and without rights | ok | ok | user 10001:10001, read-only True, CapDrop ['ALL'], ['no-new-privileges:true'] |
| 1.13 | console cannot write to its own system | ok | ok | touch: cannot touch '/planted': Read-only file system |
| 1.17 | control: console did not crash | ok | ok | restarts 0 |
| 1.13 | proxy runs without root and without rights | ok | ok | user 101:101, read-only True, CapDrop ['ALL'], ['no-new-privileges:true'] |
| 1.13 | proxy cannot write to its own system | ok | ok | touch: /planted: Read-only file system |
| 1.17 | control: proxy did not crash | ok | ok | restarts 0 |
| 1.12 | control: gateway's audit chain is whole | ok | ok | OK: 207 records, head a768ee3791eb412dca602586feafa4f9b8716277306e0b507a323e16e2b4f306 |
| 1.12 | gateway's audit log with one line edited is noticed | ok | ok | line 104: edited or invalid record |
| 1.12 | gateway's audit log with one line deleted is noticed | ok | ok | line 104: record deleted or reordered |
| 1.12 | gateway's audit log names each kind of refusal | ok | ok | {'missing': 6, 'revoked': 15, 'expired': 2, 'scope': 1, 'group_mismatch': 6} |
| 1.12 | every accepted and every refused request is in the audit log | not in run 3 | ok | [12, 12] |
| 1.12 | control: console's audit chain is whole | ok | ok | OK: 251 records, head ce9d26b05ce48ae2fce6ddb826460c274e211599d5ec2130c343f676a5528113 |
| 1.12 | console's audit log with one line edited is noticed | ok | ok | line 126: edited or invalid record |
| 1.12 | console's audit log with one line deleted is noticed | ok | ok | line 126: record deleted or reordered |
| 1.12 | console's audit log names each kind of refusal | ok | ok | {'missing': 11, 'invalid': 220, 'role': 4, 'tenant': 2, 'csrf': 3} |
| 1.11 | no key, token or digest in any log or answer | ok | ok | none |
| 1.17 | no stack trace, path or version in any answer | ok | ok | none |
| 1.17 | no server error in any answer | **FAIL** | ok | {'200': 62, '204': 1, '302': 5, '308': 1, '400': 37, '401': 267, '403': 17, '404': 21, '40 |
| 1.17 | no unhandled error in the container output | ok | ok | none |
