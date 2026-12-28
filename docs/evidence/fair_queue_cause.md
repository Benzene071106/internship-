# Why the fair queue failed on the B200, and the fix

**The verdict stands: FAIL**, 6 of 8 marks. The fix below was made after reading the result and has not run on a GPU.

## What was measured (MEASURED, B200, 60 trials, no request lost)

[Plan and pass marks](../fair_queue_gpu.md), [all numbers](fair_queue_b200.txt). Medians of 5 repeats of the quiet team's first-token p95. In brackets the share of the time without the queue, which may be at most 0.5.

| Burst by the other team | No queue | 16384 (judged) | 24576 (only reported) |
|---|---:|---:|---:|
| many chats | 15.5 s | 1.3 s (0.08) | 1.6 s (0.10) |
| long prompts | 9.4 s | 5.1 s (**0.54, fails**) | 1.6 s (0.17) |
| long answers | 33.1 s | 33.0 s (**0.99, fails**) | 32.9 s (0.99) |

Without a burst the queue costs nothing measurable.

## Two causes

**1. Long answers: the queue guarded the wrong thing.** It limits the prompt tokens that vLLM has not read yet, and forgets a request at its first token. 700 short prompts with long answers pass it easily and take all 512 request slots within two seconds. A chat then waits until an answer ends, whatever the queue does. The numbers fit: with and without the queue the wait is the same. [The plan of 25 December](policy_limits_prereg.md) predicted this failure before the run.

**2. Long prompts: 16384 is too small.** vLLM reads at most 8192 tokens per step, and a prompt counts as unread until its last token is read. With prompts of 3030 tokens only five fit into 16384, too few to fill every step. In the simulation 10 of 28 steps are full, against 23 of 25 with 24576. Steps that are not full are also slow on this server, because their token count is mostly not a multiple of 4. So the whole burst took 1.81 times as long on the GPU (1.71 in the simulation), and the quiet team waited behind it. If that slowdown is taken out of the simulation, 16384 works. This cause is inferred from the simulation, which matches the measured times. The step sizes were not logged on the GPU.

The simulator's own score for this run is also FAIL. It said that 16384 would halve the wait for long prompts (0.33) and the GPU gave 0.54. Its median error over all waits was 9.2%.

## The fix

| Cause | Change |
|---|---|
| 1 | New optional setting `slots`: the Gateway also counts running answers, and one team may hold at most 448 of 512 slots. The rest of its requests wait in the Gateway. |
| 2 | `max_pending_tokens: 24576`, three full steps instead of two. No new code. |

The queue without `slots` is unchanged. [How to set it](../fair_queue.md).

## What speaks for it

| Burst | Servers (of 80 simulated) that meet both marks: 16384 | 24576 with `slots` | On the GPU |
|---|---:|---:|---|
| many chats | 80 | 80 | 24576 without `slots`: meets both marks |
| long prompts | 69 | 80 | 24576 without `slots`: meets both marks |
| long answers | 26 | 80 | `slots` never ran |

SIMULATED: 40 servers with constants up to 15% off, 40 with up to 30%. The quiet team's p95 behind long answers falls from 37 s to 2.0 s (worst 3.5 s).

## What is still open

- `slots` needs a GPU run with new bursts and marks fixed before it. The numbers above are not blind: the fix was chosen with these bursts.
- 24576 is three steps for prompts of about 3000 tokens. Much longer prompts may need more.
- `slots` protects request slots, not KV memory.
- The queue stays off by default.
