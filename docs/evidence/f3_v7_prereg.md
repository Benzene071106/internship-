# F3 v7 for crowds that grow slowly: plan

Written on 26 December 2026, before the judge run. v7 (`twinloop/f3_crowds.py`) is a candidate next to [v6](f3_v6_prereg.md). It changes no answer of v4, v5 or v6. The [third F3 test](f3_third_prereg.md) on the DGX judges v6 and stays as it is at commit `71d1c0f`.

**Problem.** The rehearsal of the second worst case showed it: 520 clients join evenly over 300 s, pause about 5 s after each answer, and overload the server. v6 did not see that they are clients. It replayed them as a steady stream, gave half of the blame to an innocent team, and answered UNSURE.

**Cause.** v6 guesses the number of clients and the time over which they came, from a coarse grid of 8 times and 10 numbers. Its model depends on how many clients pause at each moment. In an overload that is a small rest: here about 13 of 520. A guess that is wrong by 3% hides it completely. With the true numbers, the same model finds the crowd.

**What v7 changes.** Only the recognition of clients.

1. v7 does not guess the number. Every answer in the log brings its client back after a pause. The requests that no answer explains are the new clients.
2. The steady stream it is compared with may now change its rate suddenly up to 4 times, each time at a cost of 3 (natural log). Without that, 34 of 221 streams with sudden changes looked like crowds.
3. A crowd must be more likely by at least 3. If v7 finds none, v6's way still counts.

## Tuning

- Recognition alone, 1,100 random incidents (seeds 80000 to 81099) whose crowds grow over 0 to 95% of the time. The cost of a change, the 4 changes and the limit of 3 were chosen here. On 800 of them, crowds of more than 20 clients that pause: v6's way finds 235 of 363, the new way 272, both together 334. Streams mistaken for a crowd: 7 of 1,156, 1, and 8.
- Whole answers, 240 incidents (seeds 82000 to 82239), one run, nothing changed after it:

| | Cases | v6 right | v7 right |
|---|---:|---:|---:|
| Clear cause, whole incident in the log | 33 | 31 | 31 |
| Clear cause, only the last 45 to 120 s judged | 105 | 98 | 103 |
| Sick server | 9 | 9 | 9 |
| Calm | 14 | 14 | 14 |

- The incident above, and seven others like it with other pauses, sizes and growth times: v6 answers UNSURE for both ordinary teams in all eight, v7 names the crowd in all eight.

## Judge run

600 new incidents with slowly growing crowds (seeds 90000 to 90599), once: `python scripts/f3_clients_cases.py slow --rows FILE`. v7 passes if all five hold:

1. right in at least 90% of the incidents with a clear cause, in each of the first two rows;
2. right more often than v6 over both rows together;
3. a wrong team or a wrong SELF in at most 5% of them;
4. NON_LOAD for at least 90% of the sick servers;
5. OK for at least 95% of the calm incidents.

Then the 1,200 incidents on which v6 was judged (`seen`). v7 also fails if it is right there less often than v6 over both rows together. They were seen before, so this can only show a loss.

### Result: PASS on all five marks, no loss on the old incidents

Run once at commit `c85d322`. MODELED.

| New incidents | Cases | v6 right | v7 right |
|---|---:|---:|---:|
| Clear cause, whole incident in the log | 110 | 106 | 108 (98.2%) |
| Clear cause, only the last 45 to 120 s judged | 228 | 219 | 221 (96.9%) |
| Sick server | 17 | 17 | 17 |
| Calm | 35 | 35 | 35 |

v7 named no wrong team and answered UNSURE in 9 of 338. Over both rows it is right in 329 (97.3%), v6 in 325 (96.2%). **The lead over v6 is only 4 incidents.** On random incidents a hidden crowd is rare. It matters where a large crowd grows slowly and nearly all of it waits.

On the 1,200 old incidents: v7 642 of 654, v6 639. One wrong name each. Calm and sick servers all right for both.

## On the DGX

Written on 26 December 2026, before the third F3 test ran. After v6 has its verdict there, v7 answers the same 25 cases once: `python scripts/f3_crowds_dgx.py DIR`. This has no mark and changes no verdict. No case there has a crowd that grows for longer than 25 s, so it can mainly show whether v7 does harm. The second worst case judges v7 with its own marks.

**What this cannot show.** The incidents come from the simulator that F3 replays with. v7 has no DGX result.
