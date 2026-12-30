# F3 v6 for long incidents with pausing clients: plan

Written on 25 December 2026, before the judge run. v6 (`twinloop/f3_clients.py`) is a candidate next to [v4](f3_v4_prereg.md) and [v5](f3_v5_prereg.md). It changes neither of them, nor J6 and the [second DGX test](f3_second_prereg.md).

**Problem.** v5 missed 21 of 149 simulated incidents of which it judged only the last minutes. In 14 of them a team had clients that read for some seconds before they ask again. v5 recognises only clients that ask again at once. The server's real speed, which F3 does not know, explained a part of the rest.

**What v6 adds.**

1. It recognises pausing clients. Such a team sends less when many of its requests are still open. v6 fits a steady stream and a fixed number of clients to the log. It takes the clients if they are more likely by at least 5 (natural log) and pause at most 60 s.
2. It learns the speed. It replays the incident at 11 speeds from 0.8 to 1.2, takes the one whose TTFTs are closest to the log, and varies it by 3% instead of 10%.

## Tuning

- On 122 earlier incidents, v5 was right in 111. With both fixes, and told which clients there are, it was right in 120. With one fix it was 112 (speed) or 117 (clients).
- Then on 300 harder incidents (seeds 50000 to 50299): requests of different length, traffic whose rate changes suddenly, pauses of 2 to 20 s on average, and servers that are 4 times too slow under a light load. The first run mistook some teams with changing traffic for clients. That is why the 60 s limit exists. The table is the second run, after that change.

| Second tuning run | Cases | v5 right | v6 right |
|---|---:|---:|---:|
| Clear cause, whole incident in the log | 48 | 44 | 48 |
| Clear cause, only the last 45 to 120 s judged | 121 | 110 | 116 |
| Sick server (answer: NON_LOAD) | 12 | 12 | 12 |
| Calm (answer: OK) | 17 | 16 | 16 |

## Judge run

600 other incidents of the harder kind (seeds 60000 to 60599), once. v6 passes if all five hold:

1. right in at least 90% of the incidents with a clear cause, in each of the first two rows;
2. right more often than v5 over both rows together;
3. a wrong team or a wrong SELF in at most 5% of them;
4. NON_LOAD for at least 90% of the sick servers;
5. OK for at least 95% of the calm incidents.

Whether it also reaches the project's goal of 95% is reported separately. If a mark fails, v6 is dropped or gets a new plan and new seeds.

### Result: FAIL on mark 5

Run once at commit `b16a782`. MODELED.

| | Cases | v5 right | v6 right |
|---|---:|---:|---:|
| Clear cause, whole incident in the log | 111 | 106 | 108 (97.3%) |
| Clear cause, only the last 45 to 120 s judged | 226 | 208 | 217 (96.0%) |
| Sick server | 20 | 19 | 19 (95.0%) |
| Calm | 31 | 29 | 29 (93.5%, mark 95%) |

v6 named a wrong team in 1 of 337 and answered UNSURE in 9. Marks 1 to 4 hold, mark 5 does not, so **the run counts as failed**.

Both calm misses (seeds 60021 and 60397) have the same cause, in my test and not in v6. I called an incident calm if the median of three repetitions was under 3 s. F3 read the log of the first repetition, and in that one the victim really was over 3 s. No method that reads the log could answer OK.

## Second judge run

Written after the result above and before the second run. v6 is unchanged. Two things are new:

- Whether an incident was slow is taken from the run whose log F3 reads. The cause still comes from three repetitions.
- 600 new incidents, seeds 70000 to 70599, run once, with the same five marks.

This is a second attempt, and it must be reported as one, together with the first.

### Result: PASS on all five marks

Run once at commit `17c37ec`. MODELED.

| | Cases | v5 right | v6 right |
|---|---:|---:|---:|
| Clear cause, whole incident in the log | 98 | 93 | 97 (99.0%) |
| Clear cause, only the last 45 to 120 s judged | 218 | 193 | 214 (98.2%) |
| Sick server | 15 | 15 | 15 |
| Calm | 40 | 40 | 40 |

v6 named no wrong team and answered UNSURE in 5 of 316. Over both judge runs it is right in 636 of 653 incidents with a clear cause (97.4%), v5 in 600 (91.9%). So v6 reaches the 95% goal, in simulation.

## On the DGX

Written on 25 December 2026, before the second F3 test and the worst case ran. v6 needs no GPU time of its own: `scripts/f3_clients_dgx.py` reads the logs of both tests, once each, after their own scores are written. v6 stays as it is at commit `b16a782`. Nothing here changes the verdict of either test.

| Log | v6 passes if | On the simulator |
|---|---|---|
| [Second F3 test](f3_second_prereg.md) | it is right in at least 95% of the cases with a clear cause, the mark of v4. Fewer than 20 clear cases: INCONCLUSIVE | right in all 23 or 24, on 5 invented servers up to 15% off |
| [Worst case](worst_case_prereg.md) | it names `research` in event 2 and `evals` in event 5, for both ordinary teams, the mark of v4 and v5 | right in both |

v5 does as well as v6 on both. No team in these tests has clients that pause, so a pass shows only that v6 does no harm there. The part that is new in v6 gets its own test: the [third F3 test](f3_third_prereg.md).

**What this cannot show.** The incidents come from the simulator that v6 replays with, and they were made by the same rules as the tuning incidents. v6 has not been tried on a real server. Because v6 fits the speed to the log, a server that is up to 20% slower than normal is not reported as sick.
