# Submission verification notes

## F2 deliberate rejection

- Proposal: [PR #73](https://github.com/Benzene071106/internship-/pull/73), head `44b7b0f5e08e95295a5b375030c69e593f364979`, file `changes/2026-12-15-DEMO-raise-concurrency-64.json`.
- GitHub reported **failure** for the [F2 preflight job](https://github.com/Benzene071106/internship-/actions/runs/49489404444/job/152352054827) at the step that evaluates the proposed changes.
- Laptop reproduction on `403305b4c7696de96562a005dd759245b130a914`: extract that exact proposal file with `git show`, then run `python scripts/f2_gate.py <proposal> --audit <audit.sqlite>`.

The local gate returned exit code 1. This is a model estimate from the historical sweep.

| Verdict | Upper TTFT p95 (s) | Reason |
|---|---:|---|
| RISKY | 5.054 | upper TTFT prediction exceeds the group SLO |

## OTLP export

Verified on the laptop with the mock backend on CPU. The production gateway tracing setup exported to a loopback OTLP/HTTP receiver. The receiver decoded the protobuf request at `/v1/traces` and the probe printed:

```text
OTLP/HTTP receiver decoded gateway.proxy and gateway.upstream; parent and first_token verified.
```

The Compose demo uses the same exporter and sends spans to Jaeger. [Tracing configuration](../tracing.md).
