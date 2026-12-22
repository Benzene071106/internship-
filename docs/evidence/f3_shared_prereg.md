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
