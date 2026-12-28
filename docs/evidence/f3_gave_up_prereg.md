# F3 and clients that give up: a second log reader

Written on 28 December 2026, before the judge run and before the second worst case ran.

**Problem.** In the first worst case on the DGX, F3 v4 and v5 answered OK in both floods, while the ordinary teams waited about 20 s for their first token. Their clients gave up after 30 s. The Gateway logs such a request as an error, and F3's reader keeps only complete answers. So F3 is blind exactly when a team suffers most. That verdict stays FAIL.

**What is new.** `twinloop/f3_gave_up.py` reads the same log and also keeps requests that were given up:

- The TTFT is the time to the first token, if there was one. Otherwise it is the time until the client gave up. The real wait would have been longer.
- Token counts are missing in the log. The reader takes the median of the team's complete answers, or of all complete answers if the team has none.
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

**What this cannot show.** MODELED. A flood whose own clients give up is not tested. If a log holds not one complete answer, F3 can only say NON_LOAD, also when a flood is the cause. If clients give up after 30 s, F3 sees at most 30 s and may take the server for faster than it is.
