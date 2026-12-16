# T4 fairness evidence template

**PENDING - run not finished.** This page is a template. No result has been reviewed.

## What the run measures

The same offered tenant traffic goes through the gateway to a real vLLM instance on T4 under baseline and capped admission policies. The workload uses tiny requests and four-token replies, as defined by the [fairness harness](../../scripts/fairness.py). After review, label the observed latency, completion and admission outcomes **MEASURED**, with the offered workload labelled **SYNTHETIC**.

| Evidence to record | Status |
|---|---|
| Source ZIP, checksum and generating commit | PENDING - run not finished |
| Hardware, model, backend configuration and policy | PENDING - run not finished |
| Protected-tenant latency and success rate by arm | PENDING - run not finished |
| Flooding-tenant rejections and each tenant's served share | PENDING - run not finished |
| Repeat summaries, exclusions and reviewer sign-off | PENDING - run not finished |

## Evidence boundary

This workload tests gateway admission policies. It does not establish model throughput, B200 behaviour, or performance on large prompts.

Add a result row to [RESULTS.md](../RESULTS.md) only after the source ZIP is reviewed and the reported figures can be traced to its artifacts.
