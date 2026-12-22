# F3 v4 on 54 real B200 trials: 49 right, 5 unsure, 0 wrong names

Input: the committed per-request logs of the [18 December fairness runs](dgx_fairness_distinct.md) (MEASURED). F3's answers are MODELED. Reproduce with `python scripts/f3_v4_fairness_check.py`.

**Not an independent test.** The server model's step constants were read from these same logs, and there are only two tenants. The preregistered test is [J6](f3_v4_prereg.md), which has not run.

| Trials | Expected | Right | Unsure | Wrong |
|---|---|---:|---:|---:|
| 27 with the CSE flood | CSE | 22 | 5 | 0 |
| 27 with CSE capped at 16 | OK | 27 | 0 | 0 |

The cause is known because the same load was also measured with CSE capped. The modeled rise from CSE was 0.50 to 1.55 times the measured one, median 1.07. All 5 unsure answers are at flood 100, the mildest flood, where F3 puts AIML's own load and CSE close together.
