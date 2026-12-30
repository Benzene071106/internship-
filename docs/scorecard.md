# Fault scorecard

| Run | Rules | Faults that paged | False pages | Pages per fault | Verdict |
|---|---|---:|---:|---:|---|
| 1 | as they were | 5 of 7 | 1 | 1.60 | **FAIL** |
| 2, original events | changed after run 1 was planned | 7 of 7 | 0 | 1.71 | **FAIL** |
| 2, new events | the same | 7 of 7 | 1 | 1.29 | **PASS** |
| 3, original events | changed after run 2 | 7 of 7 | 0 | 1.00 | **PASS** |
| 3, new events | the same | 7 of 7 | 0 | 1.00 | **PASS** |
| 4, original events | with the telemetry alerts | 7 of 7 | 0 | 1.00 | **PASS** |
| 4, new events | the same | 7 of 7 | 0 | 1.00 | **PASS** |
| 4, [wrong data](#wrong-data-plan-written-before-its-run) | the same | 1 of 1, and 5 of 5 tickets | 0 | 1.00 | **PASS** |

Runs 3 and 4 repeat events that the rules had already seen, so their pass is a regression check.

Do the production alerts page for real faults, and stay quiet otherwise? The [drills](evidence/drills.md) load one rule for each fault, so they cannot show a false alarm. This run loads all of them.

**Label:** MEASURED, on a mock backend and a CPU. It tests the rules, routing and notifier. It says nothing about a real GPU or vLLM.

## Plan, fixed before the first run

`python -m stress.scorecard --out out/scorecard` runs four separate stacks side by side for about 55 minutes. Each has two mock vLLM replicas, the real Gateway, Prometheus with every production rule file unchanged (`availability.yml`, `predictive.yml` and the TTFT burn rules with their full windows), Alertmanager with the production routing, and the real notifier. Scrapes and evaluations are every 15 s, as on the DGX. Two tenants each send one request per second on average, with random gaps.

After 5 minutes of warm-up, each stack goes through four events. An event lasts 5 minutes unless noted, with 6 minutes of recovery after it.

| Stack | 1 | 2 | 3 | 4 |
|---|---|---|---|---|
| 1 | quiet | **Gateway crash** | half the clients give up after 0.5 s | **30% of requests fail** |
| 2 | both replicas restart in turn, 20 s each | **vLLM hangs** | no traffic at all | **KV cache climbs to 97%** (12 min) |
| 3 | a tenant floods past its cap | **all replicas down** | XID 45 and corrected memory errors | **first token takes 8 s** (10 min) |
| 4 | one 4-minute generation from an otherwise idle tenant | **critical XID** | traffic triples | one of two replicas lost |

The seven **bold** faults must page. Losing one replica must open a ticket and not page. The other eight events must not page.

## Scoring

- An incident belongs to the event during which it opened, up to 3 minutes after the event ended.
- **Recall:** faults with at least one page, out of seven. Pass mark 0.90, so all seven.
- **Precision:** pages that belong to one of the seven faults, out of all pages. Pass mark 0.80.
- **Pages per detected fault.** Pass mark 1.5.
- Any page during a fault counts as detecting it, even one with an unhelpful name. The table lists them all, so a reader can judge.
- The run is invalid if fewer than 99% of requests succeed during any warm-up.
- The verdict is PASS only if all three marks are met. The first valid run counts. A changed rule needs a new run, and earlier results stay on this page.

## Expected before run 1

I expect it to **fail**, from reading the rules:

- The Gateway crash will be missed. No rule watches whether the Gateway answers.
- The slow first token will be missed. The page needs 72% slow requests averaged over an hour, which takes about 43 minutes of total slowness.
- The 4-minute generation will page falsely. `GatewayStalled` treats any request running for over 2 minutes with nothing else finishing as a hang.
- Pages per fault will be too high, because each tenant opens its own incident for the same fault.

## Wrong data: plan, written before its run

Added on 25 December 2026 with the telemetry alerts. `--plan telemetry` runs two more stacks in which the monitoring data is wrong. The seven alerts were written by the same person at the same time, so this shows that they work in a real Prometheus and not that they find faults nobody thought of.

| Stack | 1 | 2 | 3 |
|---|---|---|---|
| 1 | vLLM renames its cache metric (8 min) | the GPU exporter answers with old numbers | **vLLM hangs, and the metric that `VLLMStalled` needs is gone** (8 min) |
| 2 | Prometheus reads a vLLM that does not serve (13 min) | the cache is reported in percent | the GPU exporter drops out for 45 s again and again (8 min) |

The bold fault must page. The other five must open a ticket and page nobody. The server is fine in all five, so a page there is a false alarm. I expect all six to come out right. The original and the new events run again beside them, because the alerts are new there too: none of them may page.

### Result, run 4

**All 38 events came out as planned: 15 of 15 faults paged, no false page, 1.00 pages per fault.** 25 December 2026, commit `2e42456`, in the cloud container of the author's session and not on a GitHub runner. Data: [original](scorecard_data/run4_original.json), [new](scorecard_data/run4_new.json), [wrong data](scorecard_data/run4_telemetry.json). A soak of the platform ran on the same machine at the same time, at low load.

| Lane | Event | Must | Result | Notified after | Pages | Tickets | What opened |
|---:|---|---|---|---:|---:|---:|---|
| 9 | a-metric-is-renamed | ticket, no page | detected | 320 s | 0 | 1 | TelemetrySignalMissing (-) |
| 9 | gpu-exporter-freezes | ticket, no page | detected | 200 s | 0 | 1 | TelemetryFrozen (-) |
| 9 | hang-while-a-metric-is-gone | page | detected | 179 s | 1 | 1 | GatewayStalled (ChatGPT-API log), TelemetrySignalMissing (-) |
| 10 | another-vllm-is-read | ticket, no page | detected | 612 s | 0 | 1 | TelemetryContradicts (-) |
| 10 | cache-in-percent | ticket, no page | detected | 132 s | 0 | 1 | TelemetryImpossible (-) |
| 10 | source-drops-out-again-and-again | ticket, no page | detected | 267 s | 0 | 1 | TelemetryGaps (-) |

- A hang still pages when the metric of `VLLMStalled` is gone, because `GatewayStalled` sees it from the Gateway.
- Reading the wrong vLLM takes 10 minutes to notice: the rate has to fall to zero over 5 minutes and stay there for 5 more.
- During the crash loops, `TelemetryGaps` opened a ticket beside the page. That is true, and adds nothing.

## Run 1: result

**FAIL.** 22 December 2026, commit `deabf56` with only the workflow file added, on a GitHub runner ([log](https://github.com/Benzene071106/internship-/actions/runs/51114966602), [data](scorecard_data/run1.json)). All 2,384 warm-up requests succeeded, so the run is valid. A first attempt had been cut off after 40 minutes when its machine restarted. It has no score, and nobody looked at the messages it had sent.

| Lane | Event | Must | Result | Notified after | Pages | Tickets | What opened |
|---:|---|---|---|---:|---:|---:|---|
| 1 | quiet | stay quiet | quiet |  | 0 | 0 | nothing |
| 1 | gateway-crash | page | **MISSED** |  | 0 | 0 | nothing |
| 1 | clients-give-up | stay quiet | quiet |  | 0 | 0 | nothing |
| 1 | errors-30-percent | page | detected | 101 s | 2 | 0 | GatewayServerErrors (ChatGPT-API log), GatewayServerErrors (GPT-4-API log) |
| 2 | rolling-restart | stay quiet | quiet |  | 0 | 1 | GatewayReplicaDown (-) |
| 2 | hang | page | detected | 182 s | 2 | 0 | GatewayStalled (ChatGPT-API log), GatewayStalled (GPT-4-API log) |
| 2 | no-traffic | stay quiet | quiet |  | 0 | 0 | nothing |
| 2 | kv-cache-climbs | page | detected | 464 s | 1 | 0 | KVCacheWillSaturateIn10m (-) |
| 3 | tenant-over-cap | stay quiet | quiet |  | 0 | 0 | nothing |
| 3 | all-replicas-down | page | detected | 88 s | 2 | 1 | GatewayReplicaDown (-), GatewayServerErrors (ChatGPT-API log), GatewayServerErrors (GPT-4-API log) |
| 3 | process-cleanup-xid | stay quiet | quiet |  | 0 | 0 | nothing |
| 3 | slow-first-token | page | **MISSED** |  | 0 | 0 | GatewayTTFTBurn (ChatGPT-API log), GatewayTTFTBurn (GPT-4-API log) |
| 4 | one-long-generation | stay quiet | **FALSE PAGE** |  | 1 | 0 | GatewayStalled (research) |
| 4 | gpu-critical-xid | page | detected | 22 s | 1 | 0 | GPUHardwareError (-) |
| 4 | traffic-triples | stay quiet | quiet |  | 0 | 0 | nothing |
| 4 | one-replica-lost | ticket, no page | detected | 86 s | 0 | 1 | GatewayReplicaDown (-) |

| Score | Result | Pass mark |
|---|---:|---:|
| Recall | 5/7 = 0.71 | 0.90 |
| Precision | 8/9 = 0.89 | 0.80 |
| Pages per detected fault | 1.60 | 1.5 |

All four predictions above came true. When the Gateway died, nobody would have been told. When every first token took 8 seconds, nobody would have been told within 10 minutes. The two `GatewayTTFTBurn` entries are for information only and page no one.

## Run 2: plan, fixed before any result of run 1 was known

I changed the rules for the four problems that I expected above, and for others that I found while doing so:

| Problem | Change |
|---|---|
| Nothing watches the Gateway | `GatewayDown`. It also sees a crash loop and a deleted target. |
| A tenant can be slow for 43 minutes before anyone is told | `GatewayTTFTSlow`: more than half of the requests are slow over 10 minutes and over 1 minute |
| A long answer looks like a hang | `GatewayStalled` now asks whether vLLM is still sending anything, not whether a request has finished |
| One page for each tenant | Tenants hit by the same alert within 10 minutes share an incident. Alertmanager holds back alerts that another one explains. |
| One hung replica of two is invisible | `VLLMStalled`, for each replica |
| A hang at night is invisible | [A synthetic probe](alerts.md#the-synthetic-probe) and `SyntheticProbeFailing` |
| A dead exporter is invisible | `ScrapeTargetDown`, a ticket |
| Slow tokens are invisible | `GatewayITLSlow`, a ticket |

Run 2 has two parts with separate scores and the same pass marks:

- **The original 16 events.** The rules were changed with these events in mind, so a pass shows only that the changes do what they were written to do.
- **16 new events**, listed below. They say more, but not enough: the same person wrote the rules and the events. A fair test needs events from someone who has not read the rules.

| Stack | 1 | 2 | 3 | 4 |
|---|---|---|---|---|
| 5 | the Gateway restarts in 40 s | **one of two replicas hangs** | a client waits 4 minutes for one answer that is not streamed | **first token takes 8 s, for one tenant** (10 min) |
| 6 | invalid requests, 5 per second | **both replicas crash again and again** (20 s up, 40 s down) | at night: one slow request every 2 minutes (10 min) | **30% errors, for one tenant** |
| 7 | first token takes 2.5 s, just inside the 3 s target (10 min) | **the Gateway crashes again and again** (20 s up, 40 s down) | the GPU exporter dies (8 min) | tokens come one per second (10 min) |
| 8 | ten times the traffic for one minute | **vLLM hangs while no one sends traffic** | one replica restarts for 90 s | **uncorrectable memory error** |

The seven **bold** faults must page. The dead exporter and the slow tokens must open a ticket and not page. The other seven must not page.

Changes to the harness: the mock vLLM reports its token count, as the real one does; every stack runs the probe; and an open ticket that turns into a page now counts as a page. The first version counted only newly opened incidents.

**Expected:** both parts pass. The most likely miss is the hang without traffic, because the probe needs up to 4 and a half minutes of the 5. The most likely extra pages come from the probe, if it fires before the alert that explains it.

## Run 2: result

**FAIL on the original events, PASS on the new ones.** 22 December 2026, commit `607824e` on a GitHub runner ([log](https://github.com/Benzene071106/internship-/actions/runs/51114971486)). Every warm-up request succeeded.

### The original events ([data](scorecard_data/run2_original.json))

| Lane | Event | Must | Result | Notified after | Pages | Tickets | What opened |
|---:|---|---|---|---:|---:|---:|---|
| 1 | quiet | stay quiet | quiet |  | 0 | 0 | nothing |
| 1 | gateway-crash | page | detected | 102 s | 1 | 0 | GatewayDown (-) |
| 1 | clients-give-up | stay quiet | quiet |  | 0 | 0 | nothing |
| 1 | errors-30-percent | page | detected | 102 s | 2 | 0 | GatewayServerErrors (ChatGPT-API log), GatewayServerErrors (ChatGPT-API log) |
| 2 | rolling-restart | stay quiet | quiet |  | 0 | 1 | GatewayReplicaDown (-) |
| 2 | hang | page | detected | 183 s | 2 | 0 | GatewayStalled (ChatGPT-API log), VLLMStalled (-) |
| 2 | no-traffic | stay quiet | quiet |  | 0 | 0 | nothing |
| 2 | kv-cache-climbs | page | detected | 466 s | 1 | 0 | KVCacheWillSaturateIn10m (-) |
| 3 | tenant-over-cap | stay quiet | quiet |  | 0 | 0 | nothing |
| 3 | all-replicas-down | page | detected | 104 s | 2 | 1 | GatewayReplicaDown (-), GatewayServerErrors (ChatGPT-API log), GatewayServerErrors (ChatGPT-API log) |
| 3 | process-cleanup-xid | stay quiet | quiet |  | 0 | 0 | nothing |
| 3 | slow-first-token | page | detected | 290 s | 2 | 0 | GatewayTTFTBurn (GPT-4-API log), GatewayTTFTSlow (ChatGPT-API log), GatewayTTFTSlow (ChatGPT-API log) |
| 4 | one-long-generation | stay quiet | quiet |  | 0 | 0 | nothing |
| 4 | gpu-critical-xid | page | detected | 23 s | 2 | 0 | GPUHardwareError (-), GPUHardwareError (-) |
| 4 | traffic-triples | stay quiet | quiet |  | 0 | 0 | nothing |
| 4 | one-replica-lost | ticket, no page | detected | 88 s | 0 | 1 | GatewayReplicaDown (-) |

Recall 7/7, precision 12/12, pages per detected fault **1.71** (pass mark 1.5).

### The new events ([data](scorecard_data/run2_new.json))

| Lane | Event | Must | Result | Notified after | Pages | Tickets | What opened |
|---:|---|---|---|---:|---:|---:|---|
| 5 | gateway-restart-40-s | stay quiet | quiet |  | 0 | 0 | nothing |
| 5 | one-replica-hangs | page | detected | 197 s | 1 | 0 | VLLMStalled (-) |
| 5 | long-non-streaming-answer | stay quiet | quiet |  | 0 | 0 | nothing |
| 5 | one-tenant-slow | page | detected | 313 s | 2 | 0 | GatewayTTFTBurn (GPT-4-API log), GatewayTTFTSlow (GPT-4-API log), GatewayTTFTSlow (GPT-4-API log) |
| 6 | invalid-requests | stay quiet | quiet |  | 0 | 0 | nothing |
| 6 | vllm-crash-loop | page | detected | 100 s | 1 | 1 | GatewayReplicaDown (-), GatewayServerErrors (ChatGPT-API log) |
| 6 | slow-night-trickle | stay quiet | **FALSE PAGE** |  | 1 | 0 | GatewayTTFTSlow (GPT-4-API log) |
| 6 | errors-for-one-tenant | page | detected | 100 s | 1 | 0 | GatewayServerErrors (GPT-4-API log) |
| 7 | just-inside-the-target | stay quiet | quiet |  | 0 | 0 | nothing |
| 7 | gateway-crash-loop | page | detected | 131 s | 1 | 0 | GatewayDown (-) |
| 7 | gpu-exporter-dies | ticket, no page | detected | 326 s | 0 | 1 | ScrapeTargetDown (-) |
| 7 | tokens-come-slowly | ticket, no page | detected | 308 s | 0 | 1 | GatewayITLSlow (GPT-4-API log) |
| 8 | one-minute-burst | stay quiet | quiet |  | 0 | 0 | nothing |
| 8 | hang-without-traffic | page | detected | 224 s | 1 | 0 | SyntheticProbeFailing (-) |
| 8 | one-replica-restarts-for-90-s | stay quiet | quiet |  | 0 | 1 | GatewayReplicaDown (-) |
| 8 | uncorrectable-memory-error | page | detected | 8 s | 2 | 0 | GPUHardwareError (-), GPUHardwareError (-) |

Recall 7/7, precision 9/10 = 0.90, pages per detected fault 1.29.

### What to make of it

- **Every fault paged**, in 8 seconds to 8 minutes. The slowest is the KV cache, which has to climb for a while first.
- **The page count includes reminders, against the plan.** The plan counts an open ticket that turns into a page. My code also counted the reminder that goes out when nobody acknowledges a page for 5 minutes. Counted as planned, the original events give 8 pages for 7 faults (1.14, which would pass), and the new ones 7 for 7 with a precision of 7/8 (0.88, still a pass). **The verdicts above stay as the frozen code gave them.** Run 3 counts as planned.
- **A real false page.** A few slow requests at night paged, while the last fast ones left the 10-minute window. The rule asked for 10 requests, not for 10 slow ones.
- **A real extra page.** When the hang ended, `VLLMStalled` resolved one check before `GatewayStalled`, which it had been holding back, so that one paged at the end of the fault.
- **Tickets were escalated too.** The scorecard does not count this, but its messages show it: a second person would have been called at night for a ticket.

## Run 3: plan, fixed before the run

Changes since run 2, all for the points above:

| Problem | Change |
|---|---|
| A few slow requests page | `GatewayTTFTSlow` and `GatewayITLSlow` need at least 10 slow requests |
| A page when a hang ends | `VLLMStalled` keeps firing for one more minute, so what it holds back resolves first |
| Tickets are escalated | Only pages are |
| Reminders counted as pages | The harness counts them as planned |

Run 3 repeats all 32 events with other random gaps between the requests (`--first-seed 101`). Two parts, two scores, the same pass marks as before. **The rules have now seen all of these events, so a pass is a regression check and not new evidence.** Evidence from here on has to come from a [real GPU](scorecard_gpu.md) and from events that someone else writes.

**Expected:** both parts pass, with no false page.

## Run 3: result

**PASS on both parts, with no false page.** 22 December 2026, commit `634dd3a` on a GitHub runner ([log](https://github.com/Benzene071106/internship-/actions/runs/51132066847)). As the plan says, this is a regression check and not new evidence.

### The original events ([data](scorecard_data/run3_original.json))

| Lane | Event | Must | Result | Notified after | Pages | Tickets | What opened |
|---:|---|---|---|---:|---:|---:|---|
| 101 | quiet | stay quiet | quiet |  | 0 | 0 | nothing |
| 101 | gateway-crash | page | detected | 87 s | 1 | 0 | GatewayDown (-) |
| 101 | clients-give-up | stay quiet | quiet |  | 0 | 0 | nothing |
| 101 | errors-30-percent | page | detected | 87 s | 1 | 0 | GatewayServerErrors (ChatGPT-API log) |
| 102 | rolling-restart | stay quiet | quiet |  | 0 | 1 | GatewayReplicaDown (-) |
| 102 | hang | page | detected | 192 s | 1 | 0 | VLLMStalled (-) |
| 102 | no-traffic | stay quiet | quiet |  | 0 | 0 | nothing |
| 102 | kv-cache-climbs | page | detected | 474 s | 1 | 0 | KVCacheWillSaturateIn10m (-) |
| 103 | tenant-over-cap | stay quiet | quiet |  | 0 | 0 | nothing |
| 103 | all-replicas-down | page | detected | 101 s | 1 | 1 | GatewayReplicaDown (-), GatewayServerErrors (ChatGPT-API log) |
| 103 | process-cleanup-xid | stay quiet | quiet |  | 0 | 0 | nothing |
| 103 | slow-first-token | page | detected | 317 s | 1 | 0 | GatewayTTFTBurn (ChatGPT-API log), GatewayTTFTSlow (ChatGPT-API log) |
| 104 | one-long-generation | stay quiet | quiet |  | 0 | 0 | nothing |
| 104 | gpu-critical-xid | page | detected | 12 s | 1 | 0 | GPUHardwareError (-) |
| 104 | traffic-triples | stay quiet | quiet |  | 0 | 0 | nothing |
| 104 | one-replica-lost | ticket, no page | detected | 91 s | 0 | 1 | GatewayReplicaDown (-) |

Outside every event: 0 incidents opened.

| Score | Result | Pass mark |
|---|---:|---:|
| Recall (faults that paged) | 7/7 = 1.00 | 0.90 |
| Precision (pages that belong to a fault) | 7/7 = 1.00 | 0.80 |
| Pages per detected fault | 1.00 | 1.5 |

### The new events ([data](scorecard_data/run3_new.json))

| Lane | Event | Must | Result | Notified after | Pages | Tickets | What opened |
|---:|---|---|---|---:|---:|---:|---|
| 105 | gateway-restart-40-s | stay quiet | quiet |  | 0 | 0 | nothing |
| 105 | one-replica-hangs | page | detected | 192 s | 1 | 0 | VLLMStalled (-) |
| 105 | long-non-streaming-answer | stay quiet | quiet |  | 0 | 0 | nothing |
| 105 | one-tenant-slow | page | detected | 309 s | 1 | 0 | GatewayTTFTBurn (GPT-4-API log), GatewayTTFTSlow (GPT-4-API log) |
| 106 | invalid-requests | stay quiet | quiet |  | 0 | 0 | nothing |
| 106 | vllm-crash-loop | page | detected | 102 s | 1 | 1 | GatewayReplicaDown (-), GatewayServerErrors (ChatGPT-API log) |
| 106 | slow-night-trickle | stay quiet | quiet |  | 0 | 0 | nothing |
| 106 | errors-for-one-tenant | page | detected | 102 s | 1 | 0 | GatewayServerErrors (GPT-4-API log) |
| 107 | just-inside-the-target | stay quiet | quiet |  | 0 | 0 | nothing |
| 107 | gateway-crash-loop | page | detected | 130 s | 1 | 0 | GatewayDown (-) |
| 107 | gpu-exporter-dies | ticket, no page | detected | 309 s | 0 | 1 | ScrapeTargetDown (-) |
| 107 | tokens-come-slowly | ticket, no page | detected | 309 s | 0 | 1 | GatewayITLSlow (GPT-4-API log) |
| 108 | one-minute-burst | stay quiet | quiet |  | 0 | 0 | nothing |
| 108 | hang-without-traffic | page | detected | 216 s | 1 | 0 | SyntheticProbeFailing (-) |
| 108 | one-replica-restarts-for-90-s | stay quiet | quiet |  | 0 | 1 | GatewayReplicaDown (-) |
| 108 | uncorrectable-memory-error | page | detected | 18 s | 1 | 0 | GPUHardwareError (-) |

Outside every event: 0 incidents opened.

| Score | Result | Pass mark |
|---|---:|---:|
| Recall (faults that paged) | 7/7 = 1.00 | 0.90 |
| Precision (pages that belong to a fault) | 7/7 = 1.00 | 0.80 |
| Pages per detected fault | 1.00 | 1.5 |

## The same events with fair queueing on

**PASS on both parts: 14 of 14 faults paged, no false page.** 22 December 2026, branch `scorecard/fair-queue` on a GitHub runner ([log](https://github.com/Benzene071106/internship-/actions/runs/51162290869), data: [original](scorecard_data/fair_queue_original.json), [new](scorecard_data/fair_queue_new.json)). The [fair queue](fair_queue.md) had a limit of 8 tokens, far below the suggested 16384, so that it could hold requests during the faults.

The original events gave 1.29 pages per fault, against 1.00 in run 3 without the queue. The two extra pages came when the first token took 8 s, because waiting in the queue made it later still. The mark is 1.5.
