# Proactive alerts

`monitoring/rules/predictive.yml` alerts on a trend before a resource runs out.
Each rule pairs a `predict_linear` or `deriv` trend with a current-level guard,
so a fast change on a mostly empty resource does not page.

| Alert | Fires when | Lead time in the unit tests |
|---|---|---|
| HostDiskWillFillIn4h | under 25% free and the 1 h trend reaches zero within 4 h | silent at 8 min, firing by 15 min; the disk empties at ~3 h 20 min (≥ 3 h 05 min lead) |
| HostMemoryWillExhaustIn1h | under 20% available and the 30 min trend reaches zero within 1 h | silent at 9 min, firing by 20 min; exhaustion at ~48 min (≥ 28 min lead) |
| KVCacheWillSaturateIn10m | KV cache above 60% and the 5 min trend reaches 95% within 10 min | silent at 6 min, firing at 9 min; saturation at ~16.5 min (≈ 7.5 min lead) |
| RequestQueueBuilding | more than 8 waiting and the queue grew for 5 min | silent at 4 min, firing by 12 min |

The lead times come from `promtool test rules monitoring/rules/predictive_test.yml`,
which replays synthetic series. They check rule logic, including that flat,
draining or mostly empty resources do not alert; they are not field measurements.
Host rules are also evaluated on real `node_exporter` data from the DGX host;
those results are reported separately once enough history exists.

Every alert links a runbook in `docs/runbooks/`, and capacity changes suggested
by a runbook go through the F2 gate in `changes/`.
