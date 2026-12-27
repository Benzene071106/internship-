# Known vulnerabilities in vLLM 0.11.1

**The vLLM that the DGX runs has 65 known vulnerabilities** (`pip-audit` data of 2026-12-24). All but one are fixed in newer versions; the newest is 0.35.0. We stay on 0.11.1 until the queued GPU tests have ended, because F1 to F4 are measured on it and an upgrade makes those measurements invalid. Until then the Gateway keeps the dangerous requests away from it. **This is a shield, not a fix.**

```bash
echo "vllm==0.11.1" > /tmp/v.txt && python security/pip_audit_gate.py --no-deps --disable-pip -r /tmp/v.txt
```

## What the Gateway refuses

With `auth: required`, a request may use only the [fields that plain text needs](../gateway/request_fields.py). Anything else gets 400 and never reaches vLLM. [The attack tests](../tests/security/test_attack_vllm_flaws.py) cover each row against a mock vLLM. The flaws themselves were not tried on a real one.

| What one request could do | Examples | Refused |
|---|---|---|
| Hang the engine with a regular expression | CVE-2026-55574, CVE-2026-73556, CVE-2026-105757 | `structured_outputs`, `guided_*`, JSON schemas, `tools` |
| Crash the engine, or change other tenants' answers, with a token id past the vocabulary | CVE-2026-115916, CVE-2026-93840, CVE-2026-93989 | `logit_bias`, `bad_words`, `allowed_token_ids`; prompt ids at or above `vocab_size` |
| Crash the sampler | CVE-2026-54235 | NaN and infinite numbers |
| Use up the memory | CVE-2026-34756, CVE-2026-94626 | `n` or `best_of` above 128, `kv_transfer_params` |
| Run code, or reach internal addresses, through an image, video or sound | CVE-2026-22778, CVE-2026-24779 | Everything but text in a message, `mm_processor_kwargs`, `prompt_embeds` |

Set `vocab_size` from the model's `config.json`. Without it, large token ids are not refused. `extra_request_fields: [tools]` allows a field again; do that only for a vLLM version where its flaw is fixed.

## What it cannot stop

- **Anyone who reaches vLLM's port directly.** CVE-2026-48746 gets around vLLM's own API key, so [that key](secrets.md#give-vllm-its-own-key) is not enough. Keep the port on loopback or a private network.
- **A harmful model.** Several flaws run code from a model's files. We load two named Qwen models and [check their files](supply_chain.md#model-weights).
- **One answer copied into another** (CVE-2026-73558). [By its description](https://osv.dev/vulnerability/GHSA-7m6h-x95x-82q5) this needs far more tokens in one batch than our limit of 8,192, so we expect it not to happen here. Not tested.
- **CVE-2026-9540** crashes vLLM in a way that its report does not describe. It has no fix.
- **vLLM's own packages**, such as PyTorch, are not scanned until `security/dgx_check.sh` has run.

## The real fix

[Upgrade to vLLM 0.35.0](vllm_upgrade.md) once the GPU tests have ended. Then run the F1 calibration and the F2 check again, because speed and defaults change between versions.
