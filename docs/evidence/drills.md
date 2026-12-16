# Drills (mock backend, CPU)

All times are seconds after fault injection. **Condition true** is when the alert expression first held (Prometheus `activeAt`); **paged** is when the incident notification was delivered, which includes the rule's `for` hold; **resolved** is incident resolution.

Scrape and evaluation intervals are both **15 s**. Backend-down, errors and hang are detected by the **production** rules in `monitoring/rules/availability.yml`, unchanged (2 min windows, `for: 1m`); the hang drill runs the gateway with its production 600 s timeout and 30 s client timeouts. Latency uses the TTFT burn page expression with drill-scaled 60 s / 30 s windows and no `for`; tenant-flood and exporter-down use drill rules without `for`. A drill that does not fire within its detection timeout is MISSED.

| Fault | Rules | Result | Alert | Condition true | Paged | Resolved |
|---|---|---|---|---:|---:|---:|
| backend-down | production | FIRED | GatewayServerErrors | 19.6 | 79.6 | 184.7 |
| latency | drill | FIRED | GatewayTTFTBurn | 16.4 | 16.4 | 31.4 |
| errors | production | FIRED | GatewayServerErrors | 32.9 | 92.9 | 182.9 |
| hang | production | FIRED | GatewayStalled | 19.0 | 79.0 | 94.0 |
| tenant-flood | drill | FIRED | DrillFault | 20.1 | 20.1 | 35.1 |
| exporter-down | drill | FIRED | DrillFault | 22.5 | 22.6 | 37.6 |

## What the drills changed

The first run of these drills (PR #74, `fee4bc7`) detected backend-down and errors only with drill-specific
rules, and **missed the hang**: after 65 s the gateway had returned 168 HTTP 504s, the TTFT burn rule had no
successful samples to evaluate, and nothing fired. Production monitoring had no availability alert at all, and
with the production 600 s gateway timeout a hung backend would not produce a 504 for ten minutes.

The fix added `gateway_server_errors_total` (HTTP 5xx only) and two production rules,
`GatewayServerErrors` and `GatewayStalled` (`monitoring/rules/availability.yml`, promtool-tested). In this
re-run those production rules, unchanged, detect backend-down, errors and the hang; the hang drill now uses the
production timeout and pages at 79 s.

Time to page for the production rules includes their 1-minute `for` hold, which trades about 60 s of
detection time for fewer pages on brief blips. The drill rules for latency, tenant-flood and exporter-down have
no configured hold. Delivery can still follow the time when the condition became true.
