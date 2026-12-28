# Phase 3 on a real cluster: pass marks

**Written on 28 December 2026, before the runs it judges.** Real cluster, fake model, one machine: a real Kubernetes cluster (kind) on one of GitHub's machines, whose four "nodes" are containers. The two model servers are mocks. It proves how Kubernetes, the Gateways and the database behave together. It does **not** prove several real servers, a real network, or a real model under these faults.

The test is [`smoke.py`](../../deploy/k8s/smoke.py). Rows 1, 3, 5 and 6 ran before this page was written, and their earlier results are known ([list](../high_availability.md)). Rows 2 and 4 are new, and no result of them was known.

| | While clients send requests | PASS needs |
|---|---|---|
| 1 | Both Gateways are updated | no request lost |
| 2 | **New.** One Gateway is killed with `kill -9` | at most 20 requests lost, one for each client; it serves again within 120 s |
| 3 | The database pod is killed | no request lost |
| 4 | **New.** The database is rebuilt from the backup, its old files moved aside | no request lost; everything written 3 s before is back; both Gateways share their limits again |
| 5 | The node with a Gateway is switched off | at most 60 requests lost, and none once Kubernetes knows |
| 6 | 12 requests come at once for a limit of 4, at two Gateways | exactly 4 are admitted |

"No request lost" allows a refusal by the team's limit (429, rows 3 and 4) and a connection that was never made and that the client tries again.

**Verdict:** three runs of the same commit. PASS needs every row in all three. A run that ends before the first row, for example because an image could not be loaded, is repeated. Any other failure counts and stays in the record.
