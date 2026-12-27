# F4 v3: plan of the blind test

Written and pushed before the file `BurstGPT_2.csv` was downloaded. Nobody in this project has used that file. The result goes into [f4_v3.md](f4_v3.md), whatever it is.

- **What is tested:** `forecast.core.projected_kv` with the frozen levels `ON = 1.0`, `OFF = 0.7`, two ticks of 5 s in a row. It warns when the KV cache is on course to be full within a minute.
- **Truth:** time to first token (TTFT) on the simulated server (`enginesim`, commit 5dba9c5). A breach is a minute in which more than 5% of at least 20 requests waited over 3 s, after five minutes without one. The latencies are SIMULATED. A pass says the method works in the simulator. Only J3 can say that it works on the DGX.
- **Traffic:** the first 30 days of `BurstGPT_2.csv`, release v2.0. Failed requests and requests over 4,096 tokens are left out. The traffic is sped up so that its mean tokens per second equal those of the FIT days of `BurstGPT_1.csv` at 4 times speed.
- **Worlds:** 0.75, 1 and 1.25 times that speed on the fitted server, and 1 time on a server that is 15% slower with 15% less cache, which was never used in development.
- **Rivals:** a plain KV level (40%, the best level on the development days by the same measure), the 8-requests-waiting level of `RequestQueueBuilding`, and TTFT extrapolated by one minute.
- **Right or wrong:** an alarm is right if a new breach starts within two minutes. A useful warning comes at least 30 s before the breach.

Pass needs all five, pooled over the four worlds:

1. At least 65% of the breaches are warned about.
2. At least 65% of the alarms are right.
3. The median warning comes at least 30 s before the breach.
4. ROC-AUC is at least 0.80, both on all calm ticks and on those with more than 10% of the cache in use.
5. The useful F1 is higher than that of every rival.

Development numbers, days 0 to 20 of FIT over eight worlds ([fit file](f4_v3_fit.json)): 64 of 77 breaches warned, precision 0.70, median 40 s. Days 20 to 47 were looked at during development too: 121 of 162 warned, precision 0.72, median 35 s.

```bash
python -m forecast.evaluate fit --out docs/f4_v3_fit.json
python -m forecast.evaluate blind --blind data/BurstGPT_2.csv --out docs/f4_v3_blind.json
```

## Result of the first blind test: not passed, and it could not tell

The four worlds had 2 breaches together, both sudden. F4 v3 warned about neither and gave no alarm at all. By the rule above that is a **FAIL** ([file](f4_v3_blind.json)). The new traffic is steadier than the old: its busiest four minutes are 6 times its mean, against 29 times. At the same mean load the server was never short of cache. Two breaches cannot judge any forecast.

## Second blind test, written before its data was opened

The method, the levels, the rivals and the five conditions stay the same. Only the data and the speed rule change.

- **Traffic:** days 30 to 60 of `BurstGPT_2.csv`, and days 0 to 30 of `BurstGPT_3.csv` (release v2.0). Only the days before 30 of file 2 have been used.
- **Speed:** from the speed of the first test upwards in steps of 1.25, the first at which the fitted server has at least 20 breaches. The search counts breaches and computes no alarm.
- **Verdict:** the five conditions on the eight worlds pooled. Each file is also reported alone.

```bash
python -m forecast.evaluate blind --blind data/BurstGPT_2.csv --from-day 30 --busy --out docs/f4_v3_blind2a.json
python -m forecast.evaluate blind --blind data/BurstGPT_3.csv --busy --out docs/f4_v3_blind2b.json
```

## Result of the second blind test: FAIL

Only file 2 was run ([file](f4_v3_blind2a.json)). F4 v3 warned about 9 of 119 breaches, with 21 false alarms. That already decides the pooled verdict, so file 3 was not opened.

The reason: in this traffic (median 296 prompt and 31 output tokens, sped up 21 times) the graphics chip ran out of computing time while the cache was less than half full, in 109 of the 119 breaches. A rule that watches the cache cannot see that. None of the rivals did well either: the best one, the TTFT trend, warned about 34 with 64 false alarms.

Then the search for a second signal on the opened files, over 17 signals in 26 worlds: prompt tokens waiting to be read, their rise, step length, prompt tokens per second, TTFT and its trend. The best one ranked ticks with a ROC-AUC of 0.76 half a minute ahead. As an alarm it caught 102 of 221 breaches with 307 false alarms. These breaches come from bursts that build up in seconds. No second signal was added.

Two mistakes in the scoring were found and fixed on the way, both with a test: a lull in the middle of an overload counted as a recovery, and a breach could "start" when fast requests left the one-minute window. The fit file was made again with the fixed scoring. The first two verdicts stand as they were scored.

## Third blind test, written before `BurstGPT_3.csv` was opened

**The claim is now narrower: F4 v3 warns before the KV cache runs full.** The rule and its levels are unchanged.

- **Traffic:** days 0 to 30 of `BurstGPT_3.csv`.
- **Servers:** the fitted server with 50%, 35% and 25% of its cache, as when other jobs hold GPU memory. For each, the lowest speed from 4 upwards in steps of 1.25 with at least 20 breaches. The search computes no alarm.
- **A cache breach** is one where the cache reached 95% between 10 s before and 60 s after its start.
- **Pass** needs all five: at least 65% of the cache breaches warned; at least 65% of all alarms right, whatever the kind of breach; a median warning of at least 30 s; ROC-AUC of at least 0.80 on all calm ticks and on those with more than 10% of the cache in use; a higher useful F1 than every rival, over all breaches.
- With fewer than 20 cache breaches in total the test says nothing, and that is the verdict.

```bash
python -m forecast.evaluate blind --blind data/BurstGPT_3.csv --small-cache --out docs/f4_v3_blind3.json
```

## Result of the third blind test: FAIL

([file](f4_v3_blind3.json)) 14 of the 20 cache breaches were warned about, which meets that mark, and the median warning came 32.5 s before. But only 32 of 220 alarms were right (15%, needed 65%), and ROC-AUC was 0.58 on all calm ticks and 0.72 on the busy ones (needed 0.80). 126 of the 146 breaches came without a full cache, even on servers with a quarter of it. No rival did better: the plain cache level had 218 false alarms, the TTFT trend 999.
