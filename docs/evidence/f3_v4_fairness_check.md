# F3 v4 on 54 real B200 trials: 48 right, 5 unsure, 1 wrong

Input: the committed per-request logs of the [18 December fairness runs](dgx_fairness_distinct.md) (MEASURED). F3's answers are MODELED. Reproduce with `python scripts/f3_v4_fairness_check.py`.

**Not an independent test.** The server model's step constants were read from these same logs, two of F3's settings were chosen after seeing these trials, and there are only two tenants. The preregistered test is [J6](f3_v4_prereg.md), which has not run.

| Trials | Expected | Right | Unsure | Wrong |
|---|---|---:|---:|---:|
| 27 with the CSE flood | CSE | 21 | 5 | 1 |
| 27 with CSE capped at 16 | OK | 27 | 0 | 0 |

The cause is known because the same load was also measured with CSE capped. The modeled rise from CSE was 0.47 to 1.34 times the measured one, median 0.97. The wrong answer blamed AIML itself instead of CSE. It and 4 of the 5 unsure answers are at flood 100, the mildest flood, where F3 puts AIML's own load and CSE close together. The other unsure answer is at flood 150.
