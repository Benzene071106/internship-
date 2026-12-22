# Fault scorecard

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

## Results

Run 1 is not finished yet. A first attempt on 22 December was cut off after 40 minutes, because the machine it ran on restarted. The harness writes its score at the end, so there is none, and nobody looked at the messages it had sent. The same commit was started again on a GitHub runner.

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
