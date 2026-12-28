# F3 and clients that give up: a second log reader

Written on 28 December 2026, before the judge run and before the second worst case ran.

**Problem.** In the first worst case on the DGX, F3 v4 and v5 answered OK in both floods, while the ordinary teams waited about 20 s for their first token. Their clients gave up after 30 s. The Gateway logs such a request as an error, and F3's reader keeps only complete answers. So F3 is blind exactly when a team suffers most. That verdict stays FAIL.

**What is new.** `twinloop/f3_gave_up.py` reads the same log and also keeps requests that were given up:

- The TTFT is the time to the first token, if there was one. Otherwise it is the time until the client gave up. The real wait would have been longer.
- Token counts are missing in the log. The reader takes the median of the team's complete answers, or one token if the team has none (since the third judge run, see below).
- Left out: refused requests (HTTP 4xx, 502, 503), and requests given up within the target without a first token.

The usual reader and the method of [v7](f3_v7_prereg.md) do not change. Without given-up requests, both readers return the same.

## Try

100 simulated incidents (seeds 100000 to 100099), v7 with both readers. In the first run, large floods gave up after 30 s too: the new reader was right in 42 of 53. But the simulator goes on serving a request that its client has given up, so an impatient flood is wrong there. I then let only AIML and teams with little traffic give up, as in the worst case. The reader was not changed.

| | Cases | Usual reader | New reader |
|---|---:|---:|---:|
| Clear cause, whole incident in the log | 15 | 1 | 14 |
| Clear cause, only the last 45 to 120 s judged | 38 | 0 | 37 |
| Sick server | 2 | 1 | 2 |
| Calm | 8 | 8 | 8 |

## Judge run

400 new incidents (seeds 101000 to 101399), once: `python scripts/f3_gave_up_cases.py judge --rows FILE`. The new reader passes if all hold:

1. right in at least 90% of the incidents with a clear cause, in each of the first two rows;
2. right more often than with the usual reader;
3. a wrong team or a wrong SELF in at most 5% of them;
4. NON_LOAD for at least 90% of the sick servers;
5. OK for at least 95% of the calm incidents.

### Result: FAIL on mark 4

Run once at commit `b628616`. MODELED.

| | Cases | Usual reader | New reader |
|---|---:|---:|---:|
| Clear cause, whole incident in the log | 79 | 11 | 74 (93.7%) |
| Clear cause, only the last 45 to 120 s judged | 147 | 6 | 135 (91.8%) |
| Sick server | 11 | 5 | 9 (81.8%, mark 90%) |
| Calm | 27 | 27 | 27 |

One wrong name in 226. Marks 1, 2, 3 and 5 hold, mark 4 does not, so **the run counts as failed**.

Both misses (seeds 101020 and 101300) have the same cause: the server was so slow that nobody got a complete answer within 30 s. The reader then had no request sizes and returned nothing, and F3 said OK.

## Second judge run

Written after the result above and before the second run. One change: if the log holds not one complete answer, every request counts as one token. Such requests explain no wait, so F3 answers NON_LOAD and blames no team.

400 other incidents (seeds 102000 to 102399), once, with the same five marks. This is a second attempt and must be reported as one.

### Result: FAIL on mark 4 again

Run once at commit `78952bb`. MODELED.

| | Cases | Usual reader | New reader |
|---|---:|---:|---:|
| Clear cause, whole incident in the log | 62 | 9 | 59 (95.2%) |
| Clear cause, only the last 45 to 120 s judged | 149 | 8 | 144 (96.6%) |
| Sick server | 14 | 4 | 12 (85.7%, mark 90%) |
| Calm | 27 | 27 | 27 |

One wrong name in 211. In both misses (seeds 102100 and 102380) a small team had no complete answer at all and borrowed the sizes of another team's much larger requests. F3 then blamed it.

## Third judge run

Written after both results and before the third run. One change: a team without one complete answer borrows nothing, and each of its requests counts as one token. A team whose request sizes nobody knows is never blamed for a wait.

On seeds that were seen before, the sick servers of both runs and the 100 first incidents: sick 27 of 27 (before 23), clear causes 50 of 53 (before 51), calm 8 of 8.

400 other incidents (seeds 103000 to 103399), once, with the same five marks. This is a third attempt and must be reported as one.

### Result: FAIL on mark 1, by one case

Run once at commit `c4338a4`. MODELED.

| | Cases | Usual reader | New reader |
|---|---:|---:|---:|
| Clear cause, whole incident in the log | 66 | 6 | 63 (95.5%) |
| Clear cause, only the last 45 to 120 s judged | 161 | 8 | 144 (89.4%, mark 90%) |
| Sick server | 12 | 2 | 12 |
| Calm | 23 | 23 | 23 |

One wrong name in 227.

**So the new reader failed all three judge runs, each time on one of the five marks, and there is no fourth.** Over the three runs the versions were right in 619 of 664 incidents with a clear cause (93.2%), the usual reader in 48 (7.2%). It is far better than the usual reader, but it is not proven to the level I asked for.

In all 8 misses of the third run with the answer NON_LOAD, not one request of the slow team was completed, so nobody knows how long their requests are. Borrowing sizes blamed small teams in the second run. Not borrowing hides some floods in the third. No reader can settle that. The repair belongs in the Gateway: it should log the prompt length and `max_tokens` of every request when it arrives.

In the worst case on the DGX, every ordinary team has complete answers from the quiet time before the flood. This gap does not touch it.

**What this cannot show.** MODELED. A flood whose own clients give up is not tested. A flood without one complete answer in the log gets no blame: F3 then says NON_LOAD at best. If clients give up after 30 s, F3 sees at most 30 s and may take the server for faster than it is.
