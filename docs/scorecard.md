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

None yet.
