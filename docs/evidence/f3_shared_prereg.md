# F3 shared blame: the bar, written before the judge run

This is a candidate next to F3 v4. It does not change v4 or the [J6 plan](f3_v4_prereg.md).

**Problem.** When two teams are busy together, v4 often answers UNSURE.
**Candidate.** When v4 is sure, its answer stays. When v4 says UNSURE, name every team whose share of the replayed delay is
at least 0.30 (`twinloop/f3_shared.py`). The victim's own part is reported as SELF.

**Right answer.** The largest measured part is named, and every named part really has a measured share of at least 0.20.

**Tuning.** 0.30 was chosen from five values on 160 random simulated cases (seeds 1000 to 1159). v4 was UNSURE on 73 of them;
the candidate was right on 72 and wrong on 1. These cases chose the setting, so they prove nothing.

**Judge set.** 320 other random simulated cases (seeds 5000 to 5319), run once with 0.30:

1. at least half of v4's UNSURE answers become right, and
2. at least 90% of the answers the candidate newly gives are right.

If either fails, the candidate is dropped.

**Limits known in advance.** The candidate only speaks where v4 was silent, so it can never have fewer wrong answers than v4.
Two names say less than one name. The judge servers come from the same simulator that F3 replays with, so this cannot show how
the candidate does on real vLLM.

## Judge result (run once, after the bar was committed)

286 of the 320 cases were slow. MODELED, not a DGX result.

| | right | wrong | UNSURE |
|---|---:|---:|---:|
| v4 | 155 | 5 | 126 |
| candidate | 275 | 11 | 0 |

Of v4's 126 UNSURE answers, 120 became right (95.2%; bar: half) and 6 became wrong (95.2% of new answers right; bar: 90%).
**Both parts of the bar are met.** The new answers name two teams in 125 cases and three in one.

**The gain is smaller than it looks.** Added after the judge run: always answering "CSE and OPS" on those 126 would be right
on 106 (84%), because both were made busy in every case. Picking two of the three at random would be right on 41%. So the
replay earns 14 more right answers than the best fixed answer. Wrong answers in total go from 5 to 11.

## J6: predictions, written before J6

J6 needs no extra GPU time for this: the same result file scores both versions.

```bash
python scripts/f3_shared_cases.py score <output>/coalitions/f3_cases.jsonl
```

This is what the candidate says on the simulator with F3's own step constants. AIML is the victim, so its share is SELF. On the
DGX the answers come from the real log and may differ.

| case | v4 | candidate | AIML | CSE | OPS |
|---|---|---|---:|---:|---:|
| flood-180 | CSE | CSE | 0.01 | 0.90 | 0.09 |
| flood-240 | OPS | OPS | 0.01 | 0.12 | 0.87 |
| flood-320 | CSE | CSE | 0.00 | 0.96 | 0.03 |
| flood-420 | OPS | OPS | 0.00 | 0.03 | 0.97 |
| long-prompts-20x3000 | CSE | CSE | 0.01 | 0.85 | 0.14 |
| long-prompts-30x2500 | OPS | OPS | 0.01 | 0.10 | 0.89 |
| long-prompts-45x2000 | CSE | CSE | 0.01 | 0.92 | 0.08 |
| long-prompts-30x3400 | OPS | OPS | 0.01 | 0.07 | 0.92 |
| slots-300x400 | CSE | CSE | 0.00 | 1.00 | 0.00 |
| slots-350x600 | OPS | OPS | 0.00 | 0.00 | 1.00 |
| slots-400x500 | CSE | CSE | 0.00 | 1.00 | 0.00 |
| slots-450x300 | OPS | OPS | 0.00 | 0.00 | 1.00 |
| self-200x256 | SELF | SELF | 0.96 | 0.00 | 0.04 |
| self-300x256 | SELF | SELF | 0.97 | 0.03 | 0.00 |
| self-40x2500 | SELF | SELF | 0.90 | 0.03 | 0.07 |
| self-60x2000 | SELF | SELF | 0.97 | 0.03 | 0.00 |
| mixed-80 | UNSURE | CSE, SELF | 0.46 | 0.47 | 0.08 |
| mixed-110 | OPS | OPS | 0.40 | 0.03 | 0.57 |
| mixed-140 | CSE | CSE | 0.38 | 0.62 | 0.00 |
| mixed-170 | OPS | OPS | 0.27 | 0.00 | 0.73 |
| calm-5 | OK | OK | 0.32 | 0.54 | 0.13 |
| calm-10 | OK | OK | 0.15 | 0.59 | 0.25 |
| calm-15 | OK | OK | 0.11 | 0.77 | 0.12 |
| calm-20 | OK | OK | 0.06 | 0.84 | 0.10 |
| pause-5 | NON_LOAD | NON_LOAD | 0.33 | 0.55 | 0.13 |
| pause-10 | NON_LOAD | NON_LOAD | 0.18 | 0.63 | 0.19 |
| pause-15 | NON_LOAD | NON_LOAD | 0.09 | 0.70 | 0.21 |
| pause-20 | NON_LOAD | NON_LOAD | 0.07 | 0.83 | 0.11 |
Only the four `mixed` cases have two busy teams, and v4 is expected to be UNSURE on one of them. **So J6 can expose a bad
candidate, but it cannot prove a good one.** Rule for J6:

- Count only the cases where v4 says UNSURE, with the same "right answer" as above. Pause cases are left out.
- If more than one new answer is wrong, the candidate is dropped.
- Otherwise it stays a candidate. It becomes F3's answer only after at least 10 real UNSURE cases with at least 90% right.
- v4's J6 verdict does not use any of this.
