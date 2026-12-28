# F3, second DGX test: plan

Written on 24 December 2026, before J6 has run and before any case below was measured. It is separate from [J6](f3_v4_prereg.md): neither result changes the other. F3 v4 and the [shared-blame candidate](f3_shared_prereg.md) stay exactly as they are.

**Why a second test.** J6's 28 cases were chosen by hand, most have one clear cause, and only about one is expected to end in UNSURE. So J6 cannot judge shared blame.

**What is new.**

- 51 new cases, 621 measurements. The numbers come from fixed random seeds, not from us.
- New kinds of case: bursts of 6 s instead of 2 s, and four teams instead of three.
- 15 cases with several guilty teams, and 12 random cases that were not chosen at all.
- F3 reads the Gateway's own log, as in the product. J6 gives it the times that the test's clients measured.

## Method

Victim AIML, target 3 s, three repeats, shuffled. The truth is measured as in J6: the victim runs with every subset of the other teams, and the same decision rule is applied to its measured TTFT p95. F3 gets the log of the first run with everybody. Its server settings are 512 slots and the KV cache size from vLLM's own log.

The 15 "shared" cases are the first four seeds of each hundred (all, if fewer) on which v4 said UNSURE on at least 4 of 5 simulated servers. That choice used the simulator only. In five of them the innocent team sends the most tokens, but too late to matter.

## Pass marks

**1. F3 v4**, on the 24 cases with one clear cause. The marks are those of J6. PASS needs all three:

- F3's answer equals the truth in at least 95% of the scored cases. UNSURE counts as wrong. A case whose measured parts are too close to call is not scored.
- F3 is right more often than blaming the most requests, and than blaming the most tokens.
- Where a team is the cause, the modeled rise is 0.5 to 2.0 times the measured rise in at least 90% of cases.

INCONCLUSIVE with fewer than 20 scored cases.

**2. Shared blame**, on those of the other 27 cases where v4 says UNSURE. An answer is right if it names the team with the largest measured part, and every team it names has a measured share of at least 20%. PASS needs both:

- at least 90% of the answers are right, and
- more are right than with each of four simple rules: always the same pair (three rules), or the two teams that sent the most tokens. A tie is a FAIL.

INCONCLUSIVE with fewer than 10 UNSURE cases. The product may use shared blame only after a PASS here, and only if J6 did not drop it.

**Reported without a mark:** v4 on the 12 random cases, and every case where v4 named a team that caused less than 10% of the delay. Also every case where [v5](f3_v5_prereg.md) answers differently from v4. In such short bursts it should be none.

## What makes a measurement count

- GPU memory is read every 2 s during a measurement. After it, when our server does nothing, memory and use are read again.
- If memory moved by more than 400 MiB, or the idle GPU was in use, somebody else was there. That measurement is dropped before its result is looked at, and the run stops at once.
- The next start goes on with what is missing. A finished measurement is never repeated. One case can therefore hold measurements from more than one start of our server.
- If a request fails while nobody else was there, the whole test is INVALID.
- Nothing is scored before all 621 are there. Scored once.

This cannot see a visitor who computes only during our measurement and takes no memory.

## Rehearsal

20 simulated servers whose speed differs from F3's in every constant. MODELED: the rehearsal shares its scheduler with F3, so the real result is likely worse.

| Difference | v4 right | Most requests | Most tokens | v4 verdicts | Shared blame right | Best simple rule | Shared verdicts |
|---|---:|---:|---:|---|---:|---:|---|
| up to 15% | 462 of 469 | 329 | 409 | 20 PASS | 287 of 289 | 199 | 20 PASS |
| up to 30% | 462 of 470 | 330 | 410 | 20 PASS | 285 of 287 | 196 | 20 PASS |

All v4 misses are UNSURE on `self 1`. v4 named an innocent team 2 times in 1,020 cases at 15%, and 4 times at 30%.

## Run and score

About 3 h 20 min plus the start of vLLM, estimated from simulated drain times. vLLM with `--max-num-seqs 512`, Qwen3-32B-FP8, ops venv, idle GPU.

```
python3 scripts/f3_second.py --base URL --model NAME --pid PID --vllm-log FILE --out DIR [--resume]
python3 scripts/f3_second.py --score DIR
```

`DIR/result.json` appears only when every measurement is there. The verdict goes to `DIR/verdict.json`.

## Limits

- One GPU, one model, one configuration, bursts of 2 or 6 s. The victim is always AIML.
- 24 cases cannot prove 95% in general. Even 24 right of 24 only bounds the true rate above about 88% (one-sided 95% confidence).
- The shared cases were picked because v4 is unsure there. They say nothing about how often that happens in real use.

## Cases

Requests per second × prompt words → output tokens. The last two columns are the answers on a simulated server with F3's own constants.

| Case | AIML | CSE | OPS | MECH | v4 | Shared blame |
|---|---|---|---|---|---|---|
| flood 0 | 15/s × 286 → 128 | 12/s × 114 → 128 | 380/s × 384 → 128 |  | OPS | OPS |
| long prompts 0 | 11/s × 140 → 128 | 101/s × 16 → 8 | 39/s × 2339 → 16 |  | OPS | OPS |
| slots 0 | 15/s × 211 → 64 | 43/s × 2330 → 16 | 397/s × 16 → 552 |  | OPS | OPS |
| self 0 | 43/s × 2117 → 64 | 14/s × 171 → 32 | 125/s × 16 → 8 |  | SELF | SELF |
| long burst 0 | 16/s × 223 → 64 | 11/s × 140 → 32 | 167/s × 275 → 128 |  | OPS | OPS |
| four teams 0 | 11/s × 100 → 64 | 87/s × 16 → 8 | 397/s × 215 → 128 | 12/s × 134 → 64 | OPS | OPS |
| calm 0 | 6/s × 156 → 128 | 13/s × 251 → 64 | 13/s × 326 → 32 |  | OK | OK |
| pause 0 | 8/s × 338 → 128 | 13/s × 215 → 32 | 10/s × 225 → 64 |  | NON_LOAD | NON_LOAD |
| flood 1 | 21/s × 379 → 128 | 371/s × 313 → 64 | 13/s × 121 → 128 |  | CSE | CSE |
| long prompts 1 | 23/s × 270 → 128 | 43/s × 2917 → 16 | 113/s × 16 → 8 |  | CSE | CSE |
| slots 1 | 21/s × 357 → 64 | 417/s × 16 → 580 | 43/s × 2835 → 16 |  | CSE | CSE |
| self 1 | 263/s × 217 → 128 | 116/s × 16 → 8 | 10/s × 117 → 32 |  | UNSURE | SELF, CSE |
| long burst 1 | 21/s × 175 → 64 | 146/s × 299 → 128 | 7/s × 156 → 128 |  | CSE | CSE |
| four teams 1 | 10/s × 144 → 128 | 385/s × 241 → 128 | 103/s × 16 → 8 | 8/s × 338 → 64 | CSE | CSE |
| calm 1 | 8/s × 320 → 32 | 13/s × 207 → 128 | 14/s × 186 → 64 |  | OK | OK |
| pause 1 | 6/s × 302 → 64 | 7/s × 270 → 32 | 13/s × 307 → 64 |  | NON_LOAD | NON_LOAD |
| flood 2 | 22/s × 356 → 128 | 12/s × 250 → 128 | 246/s × 223 → 128 |  | OPS | OPS |
| long prompts 2 | 24/s × 260 → 128 | 83/s × 16 → 8 | 34/s × 3472 → 32 |  | OPS | OPS |
| slots 2 | 13/s × 302 → 200 | 50/s × 2164 → 16 | 449/s × 16 → 595 |  | OPS | OPS |
| self 2 | 212/s × 207 → 128 | 13/s × 272 → 128 | 80/s × 16 → 8 |  | SELF | SELF |
| long burst 2 | 14/s × 322 → 128 | 8/s × 260 → 128 | 185/s × 369 → 128 |  | OPS | OPS |
| four teams 2 | 10/s × 226 → 64 | 134/s × 16 → 8 | 288/s × 346 → 128 | 6/s × 323 → 64 | OPS | OPS |
| calm 2 | 14/s × 233 → 32 | 14/s × 104 → 128 | 8/s × 293 → 64 |  | OK | OK |
| pause 2 | 9/s × 289 → 128 | 14/s × 175 → 32 | 11/s × 335 → 128 |  | NON_LOAD | NON_LOAD |
| shared victim+CSE 9016 | 141/s × 256 → 300 | 29/s × 1500 → 32 | 59/s × 2727 → 16 |  | UNSURE | CSE, SELF |
| shared victim+CSE 9048 | 29/s × 1500 → 128 | 86/s × 256 → 32 | 62/s × 2721 → 16 |  | UNSURE | SELF, CSE |
| shared victim+CSE 9058 | 61/s × 700 → 300 | 129/s × 256 → 32 | 58/s × 2651 → 16 |  | CSE | CSE |
| shared victim+CSE 9073 | 113/s × 256 → 128 | 82/s × 256 → 300 | 5/s × 189 → 32 |  | CSE | CSE |
| shared victim+OPS 9125 | 157/s × 256 → 300 | 9/s × 170 → 32 | 29/s × 1500 → 32 |  | OPS | OPS |
| shared victim+OPS 9132 | 48/s × 700 → 300 | 42/s × 2706 → 16 | 29/s × 1500 → 128 |  | OPS | OPS |
| shared victim+OPS 9174 | 157/s × 256 → 300 | 40/s × 2710 → 16 | 29/s × 1500 → 128 |  | UNSURE | OPS, SELF |
| shared CSE+OPS 9203 | 7/s × 249 → 64 | 29/s × 1500 → 128 | 29/s × 1500 → 300 |  | UNSURE | CSE, OPS |
| shared CSE+OPS 9206 | 13/s × 341 → 64 | 142/s × 256 → 128 | 129/s × 256 → 300 |  | CSE | CSE |
| shared CSE+OPS 9211 | 8/s × 309 → 32 | 118/s × 256 → 128 | 153/s × 256 → 300 |  | UNSURE | OPS, CSE |
| shared CSE+OPS 9212 | 9/s × 296 → 32 | 60/s × 700 → 32 | 61/s × 700 → 128 |  | UNSURE | CSE, OPS |
| shared all 9301 | 112/s × 256 → 128 | 29/s × 1500 → 300 | 61/s × 700 → 300 |  | UNSURE | CSE, OPS |
| shared all 9302 | 123/s × 256 → 32 | 29/s × 1500 → 128 | 29/s × 1500 → 300 |  | UNSURE | CSE, OPS |
| shared all 9306 | 87/s × 256 → 128 | 148/s × 256 → 300 | 143/s × 256 → 300 |  | UNSURE | OPS, CSE |
| shared all 9308 | 54/s × 700 → 300 | 29/s × 1500 → 32 | 49/s × 700 → 32 |  | UNSURE | CSE, OPS |
| random 9400 | 112/s × 64 → 300 | 38/s × 256 → 300 | 5/s × 199 → 64 |  | OK | OK |
| random 9401 | 144/s × 256 → 128 | 133/s × 256 → 32 | 29/s × 1500 → 128 |  | CSE | CSE |
| random 9402 | 10/s × 335 → 64 | 61/s × 700 → 128 | 7/s × 249 → 32 |  | CSE | CSE |
| random 9403 | 29/s × 1500 → 32 | 61/s × 700 → 128 | 7/s × 227 → 128 |  | CSE | CSE |
| random 9404 | 70/s × 256 → 128 | 9/s × 103 → 64 | 29/s × 1500 → 32 |  | OPS | OPS |
| random 9405 | 10/s × 209 → 64 | 156/s × 64 → 32 | 9/s × 148 → 128 |  | OK | OK |
| random 9406 | 7/s × 173 → 128 | 12/s × 111 → 32 | 32/s × 700 → 128 |  | OPS | OPS |
| random 9407 | 61/s × 700 → 300 | 11/s × 179 → 128 | 29/s × 1500 → 300 |  | OPS | OPS |
| random 9408 | 13/s × 255 → 32 | 9/s × 130 → 128 | 13/s × 237 → 32 |  | OK | OK |
| random 9409 | 157/s × 256 → 32 | 64/s × 64 → 300 | 126/s × 64 → 300 |  | SELF | SELF |
| random 9410 | 61/s × 700 → 300 | 50/s × 700 → 32 | 85/s × 256 → 32 |  | UNSURE | CSE, SELF |
| random 9411 | 112/s × 256 → 128 | 114/s × 256 → 32 | 61/s × 700 → 32 |  | OPS | OPS |

## Change to the check for other users, 28 December, before any trial was saved

The first start on the DGX paused before trial 1: the memory in use rose from 172,920 to 173,532 MiB. That is our own vLLM, which takes about 612 MiB more once, at its first load with 512 slots. `scripts/gpu_alone.py` and `scripts/holiday.sh` have allowed that single step since 25 December; this test's own check did not. Now it allows one step up of 400 to 800 MiB per server start. Any other movement, a second step, or use of the GPU between two trials still drops the trial. Cases, marks and scoring are unchanged, and so is the third test (`scripts/f3_third.py`), which uses the same loop.
