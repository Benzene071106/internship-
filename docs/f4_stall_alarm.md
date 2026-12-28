# F4's "false" alarm after a stall: cause and fix

28 December 2026. Written after `forecast.trouble` was scored. **The verdicts stay as scored: v3, v5 and v6 FAIL the stall part.**

**Cause.** The test stopped recording too early. A warning counts as false if the cache is not full, and no new breach starts, within two minutes. In the busy stall episode the engine stood still from 120 s to 210 s. v6 warned at 275 s, and the recording ended at 300 s.

MEASURED on the DGX ([readings](evidence/f4_trouble_readings.txt), episode 11): the cache was at 21% before the stall, 64% after the backlog was read, 48% when part of it was done, 70% at the warning, and 84% and still rising at the last reading. At that pace it is 95% full about 22 s later. Nobody can say from this recording that the warning was false. The two warnings of v3, at 225 s and 280 s, are open for the same reason.

SIMULATED, the same episode with the same load for five minutes longer, 40 random continuations on each of four servers: the cache filled within two minutes of the warning in **160 of 160** runs. A stall leaves so many requests running together that the server becomes slower and does not recover by itself at this load. So the warning was probably right.

**Fix.** The rule is not changed. Looking away for longer after a stall would have passed this test, but on 259 development stalls it saves up to 4 false warnings and misses 5 to 9 more moments with a full cache. What is repaired is the judging: `python -m forecast.settled` sorts warnings into right, false, and **open**, when the recording ended before two minutes were over.

- For `forecast.trouble`: `python -m forecast.settled --trouble DIR`.
- For the second round, which has the same weakness: `python -m forecast.settled --round2 DIR`. The simulator expects 4 of v6's 8 false warnings to be open. Its frozen marks still count them as false, so this is reported beside the verdict and decides nothing.
- A future stall test must record at least two minutes longer than the last warning it judges.

**For the report:** "F4 failed the stall check as it was written. The one false alarm of the repaired version came 25 seconds before the recording ended, with the cache at 84% and rising. In simulation such a warning is right, but on the GPU this is not proven."

**Limits.** One episode on one server. The continuation is simulated only.
