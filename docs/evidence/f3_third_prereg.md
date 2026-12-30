# Third F3 test on the DGX: long incidents for F3 v6

Written on 26 December 2026, before the run. I had seen no result of J6 or of the [second F3 test](f3_second_prereg.md). It judges [v6](f3_v6_prereg.md) as it is at commit `b16a782` (`twinloop/f3_clients.py`). No queued test has clients that read for some seconds before they ask again. That is the situation v6 was made for.

## What is measured

- 25 cases, 72 measurements, once each, in shuffled order. Each lasts 120 s plus the time until the last answer.
- `two busy` (8): too many clients that pause, next to a second busy team. `pausing` (4), `waiting` (1, clients that ask again at once) and `self` (2): one crowd next to a harmless team. `gone` (2): a flood that ends after about a minute, so its team sends nothing in the last 45 s. `calm` (4). `stopped` (4): light load, and vLLM is stopped for 15 s.
- Every team runs with and without each other team. That gives the truth: how much longer AIML waits because of each team. The clients behave by their own rule on the real server, whatever F3 assumes.
- F3 reads the Gateway's log of the run with everybody. It is asked twice per case: about the whole incident, and about its last 45 s only. The truth is computed for the same period.

## Pass marks

PASS needs all four:

1. v6 is right in at least 90% of the answers with a clear cause (SELF, CSE or OPS), for the whole incident and for the last 45 s separately. UNSURE counts as wrong. If the measured parts are too close to call, the answer is not scored.
2. v6 is right in at least 90% of the answers where no team is to blame (OK or NON_LOAD).
3. v6 names a wrong team in at most 1 answer.
4. v6 is right more often on the clear causes than blaming the most requests, and than blaming the most tokens.

INCONCLUSIVE with fewer than 12 scored answers in any of the three groups. v4 and v5 are judged beside v6 and reported without a mark. v6 replaces v5 as the candidate for the product only if it passes and is right at least as often as v5.

A measurement counts by the rules of the [second test](f3_second_prereg.md#what-makes-a-measurement-count): a visitor on the GPU drops the running measurement before its result is looked at, a failed request makes the test INVALID, and nothing is scored before all 72 are there. Scored once.

## Rehearsal

Simulated servers whose speed differs from F3's in every constant. MODELED: F3 replays with the same simulator, so the real result is likely worse.

| Difference | Servers | Whole, clear: v4 / v5 / v6 | Last 45 s, clear: v4 / v5 / v6 | Nobody to blame: v6 | Most tokens, both clear groups | Verdicts |
|---|---:|---|---|---|---|---|
| up to 15% | 20 | 320 / 320 / 320 of 320 | 0 / 264 / 320 of 321 | 320 of 320 | 541 of 641 | 20 PASS |
| up to 30% | 8 | 127 / 127 / 128 of 128 | 1 / 103 / 128 of 128 | 128 of 128 | 216 of 256 | 8 PASS |

So only the last 45 s can show a difference between v5 and v6.

**How the cases were made.** I drew them from one fixed seed and changed the load rules several times on the simulator. The first set was too easy: v4, v5, v6 and "most tokens" all got every whole incident right. The later sets were too long, or the waits were several minutes. I looked at the answers of v4, v5 and v6 while doing that, so the advantage over v5 in the rehearsal is not a blind result. No v6 code changed, and nothing was measured on a GPU.

## Run and score

About 3 h 15 min with the start of vLLM: 169 to 184 minutes of traffic in the rehearsal, plus the checks in between. vLLM with `--max-num-seqs 512`, Qwen3-32B-FP8, ops venv, quiet GPU.

```
python3 scripts/f3_third.py --base URL --model NAME --pid PID --vllm-log FILE --out DIR [--resume]
python3 scripts/f3_third.py --score DIR
```

`DIR/result.json` appears only when every measurement is there. The verdict goes to `DIR/verdict.json`. Scoring takes about 5 minutes and needs no GPU.

## Limits

- One GPU, one model, one configuration. The victim is always AIML. Two answers about one case are not independent.
- About 16 clear answers per group cannot prove 95%. Even 16 of 16 only bounds the true rate above about 83% (one-sided 95% confidence).
- Each combination is measured once, so a case near the border can fall on either side.

## Cases and predictions

Rate or clients, then prompt tokens → output tokens. Single requests are 40% shorter to 40% longer. The predictions come from a simulated server with F3's own constants. `Truth` is what that server measures, and the three answers are those of v4, v5 and v6.

| Case | AIML | CSE | OPS | Truth, whole | Answers | Truth, last 45 s | Answers |
|---|---|---|---|---|---|---|---|
| two busy 0 | 2.4/s, 392 → 83 | 597 clients, pause 9 s, 291 → 109 | 773 clients, pause 7 s, 405 → 76 | OPS | OPS, OPS, OPS | OPS | NON_LOAD, OPS, OPS |
| two busy 1 | 1.7/s, 469 → 41 | 4.3/s, 893 → 227 | 972 clients, pause 9 s, 274 → 119 | OPS | OPS, OPS, OPS | OPS | NON_LOAD, OPS, OPS |
| two busy 2 | 2.7/s, 308 → 117 | 847 clients, pause 7 s, 574 → 130 | 379 clients, pause 9 s, 529 → 150 | CSE | CSE, CSE, CSE | CSE | NON_LOAD, CSE, CSE |
| two busy 3 | 1.6/s, 136 → 58 | 5.3/s, 878 → 180 | 778 clients, pause 5 s, 143 → 51 | UNSURE | UNSURE, UNSURE, UNSURE | UNSURE | NON_LOAD, UNSURE, UNSURE |
| two busy 4 | 2.8/s, 319 → 150 | 268 clients, pause 4 s, 302 → 55 | 818 clients, pause 7 s, 217 → 53 | OPS | OPS, OPS, OPS | OPS | NON_LOAD, UNSURE, OPS |
| two busy 5 | 1.5/s, 421 → 73 | 4.3/s, 941 → 98 | 728 clients, pause 5 s, 304 → 87 | OPS | OPS, OPS, OPS | OPS | NON_LOAD, UNSURE, OPS |
| two busy 6 | 1.5/s, 176 → 131 | 410 clients, pause 4 s, 137 → 133 | 658 clients, pause 4 s, 248 → 53 | OPS | OPS, OPS, OPS | OPS | NON_LOAD, UNSURE, OPS |
| two busy 7 | 2.8/s, 378 → 129 | 898 clients, pause 10 s, 229 → 153 | 4.7/s, 808 → 142 | CSE | CSE, CSE, CSE | CSE | NON_LOAD, CSE, CSE |
| pausing 0 | 2.8/s, 334 → 50 | 1078 clients, pause 10 s, 451 → 150 | 9 clients, pause 8 s, 519 → 164 | CSE | CSE, CSE, CSE | CSE | NON_LOAD, CSE, CSE |
| pausing 1 | 2.0/s, 292 → 48 | 797 clients, pause 3 s, 215 → 53 | 22.9/s, 48 → 8 | CSE | CSE, CSE, CSE | CSE | NON_LOAD, CSE, CSE |
| pausing 2 | 2.5/s, 479 → 102 | 15 clients, pause 4 s, 644 → 78 | 961 clients, pause 9 s, 158 → 91 | OPS | OPS, OPS, OPS | OPS | NON_LOAD, OPS, OPS |
| pausing 3 | 1.8/s, 293 → 104 | 25.2/s, 48 → 8 | 824 clients, pause 6 s, 369 → 66 | OPS | OPS, OPS, OPS | OPS | NON_LOAD, OPS, OPS |
| waiting 0 | 1.7/s, 274 → 86 | 525 clients, pause 0 s, 497 → 115 | 23 clients, pause 4 s, 716 → 103 | CSE | CSE, CSE, CSE | CSE | NON_LOAD, CSE, CSE |
| gone 0 | 1.7/s, 496 → 51 | 15 clients, pause 4 s, 584 → 77 | 14.6/s until 57 s, 1070 → 229 | OPS | OPS, OPS, OPS | OPS | NON_LOAD, OPS, OPS |
| gone 1 | 1.8/s, 362 → 64 | 12.4/s until 55 s, 1312 → 140 | 22.5/s, 48 → 8 | CSE | CSE, CSE, CSE | CSE | NON_LOAD, CSE, CSE |
| self 0 | 928 clients, pause 7 s, 377 → 151 |  | 17 clients, pause 6 s, 646 → 123 | SELF | SELF, SELF, SELF | SELF | NON_LOAD, SELF, SELF |
| self 1 | 828 clients, pause 9 s, 480 → 143 | 19.7/s, 48 → 8 |  | SELF | SELF, SELF, SELF | SELF | NON_LOAD, SELF, SELF |
| calm 0 | 1.9/s, 354 → 41 | 21 clients, pause 5 s, 633 → 141 | 15 clients, pause 5 s, 335 → 77 | OK | OK, OK, OK | OK | OK, OK, OK |
| calm 1 | 1.8/s, 170 → 146 | 19 clients, pause 8 s, 603 → 64 | 16.9/s, 48 → 8 | OK | OK, OK, OK | OK | OK, OK, OK |
| calm 2 | 2.2/s, 182 → 156 | 21 clients, pause 3 s, 461 → 153 | 19 clients, pause 7 s, 433 → 67 | OK | OK, OK, OK | OK | OK, OK, OK |
| calm 3 | 1.5/s, 251 → 50 | 28.2/s, 48 → 8 | 24 clients, pause 4 s, 519 → 117 | OK | OK, OK, OK | OK | OK, OK, OK |
| stopped 0 | 2.1/s, 245 → 159 | 21 clients, pause 7 s, 292 → 76 | 24 clients, pause 9 s, 267 → 153 | NON_LOAD | NON_LOAD, NON_LOAD, NON_LOAD | NON_LOAD | NON_LOAD, NON_LOAD, NON_LOAD |
| stopped 1 | 2.5/s, 258 → 95 | 26.3/s, 48 → 8 | 14 clients, pause 5 s, 657 → 92 | NON_LOAD | NON_LOAD, NON_LOAD, NON_LOAD | NON_LOAD | NON_LOAD, NON_LOAD, NON_LOAD |
| stopped 2 | 1.5/s, 235 → 101 | 12 clients, pause 5 s, 213 → 110 | 8 clients, pause 5 s, 798 → 67 | NON_LOAD | NON_LOAD, NON_LOAD, NON_LOAD | NON_LOAD | NON_LOAD, NON_LOAD, NON_LOAD |
| stopped 3 | 2.0/s, 463 → 51 | 20 clients, pause 4 s, 346 → 161 | 28.7/s, 48 → 8 | NON_LOAD | NON_LOAD, NON_LOAD, NON_LOAD | NON_LOAD | NON_LOAD, NON_LOAD, NON_LOAD |

## Repair of the connections to vLLM, 29 December, after an invalid run

The run at `394cb1d` stopped as INVALID at measurement 22 of 72, `stopped 0|AIML+OPS+CSE|0`, the first one that freezes vLLM: 32 requests failed. The 21 measurements before it had no failure. Nothing was scored, and that run is not used.

**Cause.** The Gateway sends new requests on connections that it already has. vLLM closes a connection that was idle for 5 s. The freeze lasts 15 s, so on waking vLLM can close the idle connections before it reads the requests that the Gateway had sent on them. Which happens first is partly chance. I reproduced this without a GPU, on a small uvicorn server that is frozen in the same way: 10 failed requests in `stopped 0` and 2 in `stopped 3`. That the DGX failed for the same reason is likely, not proven; its failed requests were sent in the first 2.2 s of the freeze, which fits.

**Repair.** In this test the Gateway opens a new connection to vLLM for every request. With it, all four `stopped` cases ran on the same stand-in with no failure. Cases, order, marks, predictions, scoring and F3 v6 are unchanged. All 72 measurements start again from zero, in a new folder.

**What this means for the result.** The Gateway in this test differs from the product here. The product can still lose requests when vLLM hangs for a few seconds; that is a separate fault, and a PASS here says nothing about it.
