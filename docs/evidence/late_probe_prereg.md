# The late warning on real vLLM: preregistration

Written 24 December 2026, before the run and before J6 has a result. Predictions are SIMULATED, collected values will be MEASURED. Scored once. The rule and its speed (5e-5 s per token) stay as they are.

**Questions J6 cannot answer:**

1. J6 scores the rule afterwards, with exact prompt sizes. Is the Gateway's own flag right at the moment a request arrives, with real text and its estimate of four characters per token?
2. Does refusing the requests that would be late get more of the others answered in time?

## The run

30 trials, about 20 minutes, on Qwen3-32B-FP8 with `max_num_seqs=2048`. Each trial has five ordinary chats a second for 25 s and one burst after 5 s. Five kinds of burst, three seeds. Every burst is sent twice with the same texts at the same times: through a Gateway that only writes down the expected wait, and through one with `refuse: true`. They take turns in going first. Nobody tries again after a refusal.

The prompts are English text from the Python manual. Prompt sizes in the plan are characters divided by four. The real sizes are in the log, and the ratio is reported.

**If the run is stopped** (added 24 December 2026, before any start): it goes on with the bursts that are missing, on a new start of the same server. A burst always has both of its Gateways on the same start. It is sent again, through both, if

- a stop, a visitor or a crash cut it off,
- the runner noted a visitor in it or in the minute after it,
- or the GPU was not idle right after it, while our own server had nothing to do.

Time and GPU decide this, never a result. The number of starts is reported with the result, and the folder keeps the log of every start.

## Pass marks

The target is a first token within 3 s. TTFT is taken from the Gateway's log.

| Answer | PASS needs |
|---|---|
| **Warning** (observing Gateway, first wave only) | the marks of J6: at least 95% of flags right, at least 70% of late requests flagged, at least 70% of bursts caught. **And** after every trial a single request expects to wait for its own prompt only, so the count is given back. With fewer than 1,000 late requests: NO VERDICT. |
| **Refusing** (the four bursts that are too big) | at least 10% more requests answered in time than without refusing, **and** at most 1% refused in the small burst |

**INVALID:** more than 1% of the requests fail for another reason than a refusal, a request is missing, or somebody else used the GPU.

## Predictions

| Burst | Requests | Late | Flags right | Late found | Refused | In time, observing | In time, refusing |
|---|---:|---:|---:|---:|---:|---:|---:|
| many chats | 2168 | 1154 | 95% | 100% | 935 | 954 | 1197 |
| long prompts | 578 | 165 | 94% | 100% | 125 | 359 | 449 |
| mixed sizes | 1148 | 577 | 99% | 92% | 358 | 500 | 700 |
| just too many | 1268 | 18 | 0% | 0% | 11 | 1250 | 1191 |
| small burst | 668 | 0 | - | - | 0 | 668 | 668 |

English text has about 4.6 characters per token, not 4 (measured on the texts of this test with cl100k, a public tokenizer close to Qwen's). So the Gateway counts about 14% too many tokens, and the table includes that.

**The warning part is a coin flip.** Pooled, I expect 95.4% of the flags to be right, and the mark is 95%. With exact prompt sizes it would be 99%. On a simulated server 20% slower it is 99.8%, on one 15% faster 83%. So this can fail while J6 passes, and then the estimate of four characters per token is the first suspect.

**The test tool was checked too** (24 December 2026, SIMULATED). All 30 trials ran live and in full size, through the real Gateways, against a server that takes the step times of the simulation. 94.9% of the flags were right: a FAIL, on a server that behaves as predicted. Refusing got 3,629 instead of 3,162 requests answered in time, 15% more: PASS.

**Refusing I expect to pass, with little room.** The simulated gain is 15%, and between 10% and 20% on servers 15% faster to 20% slower. In "just too many" refusing does harm: almost everybody would have been in time.

## Run it

```bash
python3 -m scripts.late_probe --base URL --model NAME --pid PID --vllm-log FILE --out DIR
python3 -m scripts.late_probe --score DIR      # afterwards, once
```

With `--resume` it goes on where a stopped start ended. Without it, a folder that already has bursts is refused.

For every burst it starts two Gateways of its own on free local ports and stops them. `DIR/result.json` appears only when the measurement is complete, and holds no result.
