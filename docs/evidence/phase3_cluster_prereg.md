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

## Two clusters

**Added on 28 December 2026, before the first run of this test.** Two kind clusters with one node, one Gateway and mock model servers each, and one PostgreSQL outside both. The clients are outside both clusters too, and go to the other cluster when they get no connection. Again one machine, so no distance and no real network between the clusters. The test is [`clusters.py`](../../deploy/k8s/clusters.py).

| | | PASS needs |
|---|---|---|
| 7 | 12 requests come at once to both clusters, for a limit of 4 | exactly 4 are admitted (without sharing it would be 8) |
| 8 | The first cluster holds all 4 places, and 12 more come to the second | all 12 are refused |
| 9 | One whole cluster is switched off while 20 clients send | at most 10 requests lost, one for each client that was there; no client gives up; none lost while it stays off |
| 10 | The 4 places that the dead cluster held | free for the other one within 60 s |
| 11 | The cluster is switched on again | shares limits within 300 s, serves, and row 7 holds again |

The verdict follows the same rule: three runs of one commit. A repair of the test before its first complete run is allowed, and is listed with the results. The marks above stay.

Repairs before the first complete run:
- 28 Dec, run [52292550417](https://github.com/Benzene071106/internship-/actions/runs/52292550417): row 8 failed because the four requests that were meant to hold the places ended after 2.6 s (the mock answers at most 256 tokens), not after 30 s. Now four clients ask again at once for 40 s. Rows 7 and 7's repeat had passed. Marks unchanged.

## Results, rows 1 to 6

Commit 75fe98d, three runs, each scored against the marks above. **PASS in all three, 61 of 61 checks each.** Real cluster, fake model, one machine.

| | [52291205617](https://github.com/Benzene071106/internship-/actions/runs/52291205617) | [52291208944](https://github.com/Benzene071106/internship-/actions/runs/52291208944) | [52291216892](https://github.com/Benzene071106/internship-/actions/runs/52291216892) |
|---|---|---|---|
| 2. Gateway killed: lost of answers, back after | 11 of 20,531, 1 s | 11 of 20,369, 1 s | 11 of 20,019, 2 s |
| 3. Database pod killed: lost | 0 of 305 | 0 of 302 | 0 of 298 |
| 4. Database rebuilt from backup: lost, time | 0 of 429, 17 s | 0 of 392, 17 s | 0 of 384, 20 s |
| 5. Node switched off: lost | 11 of 40,941 | 5 of 40,664 | 9 of 40,506 |

Rows 1 and 6 passed in each run too. Refusals by the team's limit (429) are not counted as lost.

## Results, rows 7 to 11

Commit 614d773 three times, and once more at 888980a (only this page changed). **PASS in all four.** Real clusters, fake model, one machine.

| | [52293261847](https://github.com/Benzene071106/internship-/actions/runs/52293261847) | [52293517338](https://github.com/Benzene071106/internship-/actions/runs/52293517338) | [52293520202](https://github.com/Benzene071106/internship-/actions/runs/52293520202) | [52293538668](https://github.com/Benzene071106/internship-/actions/runs/52293538668) |
|---|---|---|---|---|
| 7. 12 at once, limit 4 | 4 admitted | 4 | 4 | 4 |
| 8. Other cluster while the first holds all 4 | 12 of 12 refused | 12 of 12 | 12 of 12 | 12 of 12 |
| 9. Cluster switched off: lost | 10 of 26,489 | 10 of 27,179 | 10 of 26,650 | 10 of 27,382 |
| 10. Places of the dead cluster free after | 14 s | 13 s | 10 s | 11 s |
| 11. Back: shares limits after | 7 s | 6 s | 7 s | 6 s |

The 10 losses are exactly the requests that ran in the dead cluster. In row 11 the cluster shared limits within 7 s, but its first answer came only 20 to 40 s later, because the node was still starting its network. Clients that tried it in that time gave up after 10 tries. The marks allowed that, and a load balancer that checks `/health` would not send them there.
