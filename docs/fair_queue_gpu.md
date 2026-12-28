# Fair queueing on real vLLM: plan

**Written before the run. Result: FAIL, 6 of 8 marks** ([cause and fix](evidence/fair_queue_cause.md)). [fair_queue.md](fair_queue.md) has only simulated numbers. This test asks whether the queue protects a quiet team on the real GPU, and what it costs.

```bash
python3 -m stress.fair_queue_gpu --base URL --model NAME --pid PID --vllm-log FILE --out DIR
```

It uses a vLLM that is already running, with `max_num_seqs` 512 and nobody else's requests, and takes about 30 minutes. It stops only its own Gateways. `DIR/result.json` is written only when all trials are complete. Exit code: 0 pass, 1 fail or invalid, 2 not complete.

## Trials

One Gateway per setting, all in front of the same vLLM: queue off, 16384, and 24576. The quiet team sends 40 chats (286 prompt tokens, 128 output tokens) at 20 per second. At the same moment another team sends one of these bursts:

| Burst | Requests | Per second | Prompt | Output |
|---|---:|---:|---:|---:|
| none | 0 | | | |
| many chats | 600 | 300 | 286 | 128 |
| long prompts | 60 | 30 | 3030 | 32 |
| long answers | 700 | 350 | 46 | 600 |

Every combination runs 5 times, and the setting that goes first changes each time. Prompts are random, so the prefix cache does not help.

## Pass marks

Each value is the median of the 5 repeats. 16384 is judged. 24576 is only reported.

| Check | Limit |
|---|---:|
| Requests lost with the queue | 0 |
| No burst: seconds that the queue adds to the quiet team's TTFT p95 | 0.05 |
| Each burst: quiet team's TTFT p95, queue on / off | 0.5 |
| Each burst: time until all requests are done, queue on / off | 2.0 |

- **INVALID** if a request fails without the queue, or if a burst does not raise the quiet team's TTFT p95 to at least 3 times its value without a burst. Then there was nothing to protect. A failed check still counts as FAIL.
- The simulation predicts 0.08, 0.33 and 0.06 for the quiet team, and 0.98, 1.74 and 1.00 for the total time. The long prompts are therefore the likeliest to fail.
- A PASS holds for this model, these bursts and one Gateway process. It does not say that 16384 is the best value.
- The client and the Gateway are Python processes. With 740 streams they add delay of their own, in all settings alike.

`--rehearse` runs the same steps against a stand-in for vLLM. A rehearsal is never judged.
