# F3 v5 for long incidents: plan

Written on 24 December 2026, before the judge run. v5 is a candidate next to v4 (`twinloop/f3_loop.py`). It changes neither v4 nor its tests, [J6](f3_v4_prereg.md) and the [second test](f3_second_prereg.md).

**Problem.** v4 was built for bursts of a few seconds. In long incidents it has two weaknesses, both found in simulation:

1. Clients that wait for an answer before they ask again are held back by a full server. v4 replays their requests at the times in the log. It does not see that they would ask more if another team were gone, so it blames small teams too much.
2. If it gets only the last minutes, its replay starts with an empty server. It misses the queue from before and answers NON_LOAD. The live view works on such windows.

**What v5 does.** It finds teams whose requests follow their own answers, and lets them ask again in the replay. It starts the replay up to 10 minutes before the part it judges. It gives v4's answer when there is nothing of either kind.

**Settings.** A team counts as waiting clients if the median time from its last answer to its next request is less than a third of what the same requests show when shifted by 0.37, 0.71 or 1.13 s. This was my first choice and was not changed after the tuning run.

## Tuning run

240 random simulated incidents (seeds 20000 to 20239) of 2 to 7 minutes. Three teams: requests at random times, clients that ask again at once, or clients that read first. Speed differs from F3's by up to 15%. Truth: the same clients, with each team really taken away.

| Incidents with one clear cause | v4 right | v5 right | v4 NON_LOAD |
|---|---:|---:|---:|
| Whole incident in the log: 88 | 74 | 80 | 2 |
| Only the last 45 to 120 s judged: 56 | 2 | 52 | 54 |

v5 gets the earlier log in the second row and v4 does not, because v4 cannot tell the two apart. All misses of v5 are incidents where the two top teams are close, at most 0.62 to 0.35.

## Judge run

480 other incidents (seeds 30000 to 30479), once. v5 passes if all four hold:

1. right in at least 85% of the incidents with a clear cause, in each of the two rows;
2. right more often than v4 in each row;
3. it names a wrong team, or SELF wrongly, in at most 5% of them;
4. it answers OK in at least 95% of the calm incidents.

If one fails, v5 is dropped or gets a new plan and new seeds.

### Result

Run once, after the plan was committed (`21db0ed`). MODELED. 381 of the 480 incidents are used: 281 with a clear cause, 65 with several guilty teams, 35 calm. The script skips three of four calm incidents.

| Incidents with one clear cause | v4 right | v5 right | v5 UNSURE | v5 NON_LOAD | v5 wrong name | v5 OK |
|---|---:|---:|---:|---:|---:|---:|
| Whole incident in the log: 132 | 116 | 124 (93.9%) | 6 | 2 | 0 | 0 |
| Only the last 45 to 120 s judged: 149 | 4 | 128 (85.9%) | 18 | 0 | 1 | 2 |

Calm incidents answered OK: 35 of 35.

**PASS on all four marks, the first one narrowly:** 85.9% against 85%. That is below the 93% of the tuning run. v5 is not good enough for 95%. Most misses are UNSURE.

**What this cannot show.** The incidents come from the simulator that v5 replays with, so v5 has not been tried on a real server. That is for the worst-case test on the DGX. Clients that read for seconds before they ask again are not recognised; they are replayed as in v4.
