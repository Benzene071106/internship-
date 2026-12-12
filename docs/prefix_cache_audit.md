# Prefix cache audit

**Original F1 sweep: yes, it could reuse exact prompts across levels on the
same server.** The underlying prompt population is shared within a shape,
while the order varies with the level.

- The published [sweep snapshot](https://github.com/Benzene071106/internship-/tree/13158109e3cef666a2817c5668676605a99ae36c/results/sweep)
  includes per-level summary and CSV rows. The 256:64 shape has 2,064
  completions at concurrency 16 and 1,664 at concurrency 32.
- The [historical sweep runner](https://github.com/Benzene071106/internship-/blob/eecd4ea/b200/full_sweep.sh)
  starts one vLLM server before the shape loop and passes the full levels
  list to each shape's load test. It passes neither a custom seed nor a
  cache salt.
- The [historical client](https://github.com/Benzene071106/internship-/blob/eecd4ea/b200/loadtest.py)
  builds a fixed pool of 64 prompts with seed 7 and shares it across levels.
  Workers choose a pool row and replace only its first token with a value
  from 1,000 to 30,000 inclusive. Each level seeds its request RNG with
  7 plus concurrency. Matching pool-row and replacement-token pairs are
  identical prompts. No request field partitions the vLLM cache by level.

The published artifact has no per-request token IDs or per-level cache
evidence. It cannot establish which individual requests repeated or how
much any fitted response moved. Existing F1 numbers are unchanged.

For subsequent scored arms, the client records the maximum complete vLLM
prefix-cache percentage logged during the measurement window. A value
above 5% invalidates the arm. This is a periodic server-side statistic and
can carry cache history from earlier requests, so treat the check as
conservative. No log sample is recorded as null. For the native open-loop
client, the observed window spans the CLI process, including its readiness
request. Warm-up arms have their own salt and are excluded from acceptance
verdicts.
