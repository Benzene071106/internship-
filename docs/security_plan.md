# Security plan: every item and its proof

Checked on 2026-12-24 against `main` and the open pull requests 203 and 210. The items come from the Phase 1 security brief (1.1 to 1.18) and section 11 of the readiness document. **Built** means that the code exists and a test covers it. No item has been checked by anyone except the authors.

## Phase 1 brief

| Item | State | Proof | Not proven, or done differently |
|---|---|---|---|
| 1.1, 1.4, 1.5 Gateway keys and tenant identity | Built | [`test_gateway_auth.py`](../tests/test_gateway_auth.py), [`tests/security`](security_tests.md) | |
| 1.2 OIDC tokens and browser sign-in | Built | [`test_oidc.py`](../tests/test_oidc.py), [`test_console_sso.py`](../tests/test_console_sso.py), [`deploy_login_check.py`](../tests/deploy_login_check.py) with Keycloak | Your own provider. Keycloak is not part of the demo; the scripts start it. |
| 1.3, 1.6, 1.7 Console roles, tenants, CSRF | Built | [`test_console_auth.py`](../tests/test_console_auth.py), [`test_attack_console.py`](../tests/security/test_attack_console.py) | |
| 1.8, 1.9 Key rotation and revocation | Built | `test_gateway_auth.py`, `test_console_auth.py` | |
| 1.10 TLS | Built | [`smoke.sh`](../monitoring/deploy/smoke.sh) in CI, `deploy_login_check.py` | A certificate that browsers trust |
| 1.11 Secrets from files | Built | [`test_secrets_files.py`](../tests/test_secrets_files.py), [secrets](secrets.md) | No secret manager is integrated. |
| 1.12 Audit log | Built | [`test_audit_log.py`](../tests/test_audit_log.py), [`test_audit_details.py`](../tests/test_audit_details.py) | A key in use is recorded once an hour; `OPS_AUDIT_EVERY=1` records every request. Nothing copies the files off the host. |
| 1.13 Containers without root | Built | [`test_deploy_hardening.py`](../tests/test_deploy_hardening.py) | |
| 1.14 to 1.16 Scanners | Built | [Supply chain](supply_chain.md), CI | Accepted risks expire on 2027-03-15 |
| 1.17, 1.18 Attack tests | Built | [Results](security_tests.md), [evidence for each item](evidence/security_phase1.md) | |

## Readiness document, section 11

| Area | State | Proof | Not proven, or done differently |
|---|---|---|---|
| Sign-in and roles | Built for the Console and the incident notifier. Described and tried once for Grafana. | `test_audit_details.py`, [OIDC](oidc.md#grafana) | The live Grafana Cloud uses Grafana's own accounts. There is no Streamlit app. The on-call role is `operator`; a tenant viewer is a `viewer` key with a tenant. |
| Secrets | Built | As 1.11 | |
| No prompts in telemetry, redacted debug mode | Built | [`test_data_protection.py`](../tests/test_data_protection.py) | vLLM's own logs |
| Transport | Built | `test_data_protection.py`, `smoke.sh` | The proxy talks plain HTTP to the Gateway inside the Compose network. TLS to vLLM was tried on a mock. |
| Audit of limits, silences, incidents | Built | `test_audit_details.py` | Git shows who changed a limit, and the audit log when it took effect. Alertmanager does not check who silences. [Repairs](remediation.md) need the approval of a second person, and the audit log and the timeline have both names. |
| Supply chain | Built | [Supply chain](supply_chain.md) | The DGX check has not run |
| Gateway hardening | Built | `tests/security`, [limits](tenant_quotas.md) | Checks are our own code, not pydantic. **vLLM 0.11.1 has 65 known vulnerabilities.** The Gateway [refuses the fields](../tests/security/test_attack_vllm_flaws.py) that reach the ones we know of through text requests. Only an upgrade removes them, and whoever can reach vLLM's port skips the Gateway. |
| Retention and deletion | Built | `test_data_protection.py`, [data](data.md) | Nobody has checked it against the DPDP Act |

## What code in this repository cannot close

| Who | What |
|---|---|
| The owner | [Protect `main`](branch_protection.md) and turn on secret scanning. Upgrade vLLM. Get a trusted certificate. Set a vLLM key on the DGX. |
| A run on the DGX | The supply chain check. [`stress/security_gpu.py`](../stress/security_gpu.py) passed [17 of 17](evidence/security_dgx_rerun.json) on 30 December |
| Someone else | A review and a penetration test. A legal check, if real people's data is involved. |
