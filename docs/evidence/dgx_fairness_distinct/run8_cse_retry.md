# Run 8: B200 fairness with CSE retry (MEASURED)

18 December 2026. Folder `~/sweeps/dgx-fairness-20261218T110327Z-QlZco5/`, manifest status `completed`, `cse_retry: true`, label `B200 (DGX)`. GPU before and after: 936 MiB, 0%. Archive sha256 `5535cb799d57f6248ff319c7951b87ba1d8523d9e5580f0d3f9863093df6d238`. Raw zip not yet committed (needs a push from the DGX).

Settings as runs 5-7 (`DISTINCT_PROMPTS=1`, floods 100/150/300, 3 repeats, 256 words + request id, 128 output tokens) plus `CSE_RETRY=1`: CSE retries each HTTP 429 with backoff 0.25-4 s and jitter, for up to 900 s.

Medians of 3 repeats, read from each flood's `results.md` on the DGX:

| Flood | Policy | AIML p95 ms | CSE served/offered | CSE retries | CSE job s | CSE p95 s |
|---:|---|---:|---:|---:|---:|---:|
| 100 | baseline | 11051.708 | 1.000 | 0 | 11.455 | 11.050 |
| 100 | burst-cap | 5842.304 | 1.000 | 1726 | 38.663 | 33.801 |
| 150 | baseline | 12413.629 | 1.000 | 0 | 12.938 | 12.409 |
| 150 | burst-cap | 5620.480 | 1.000 | 3375 | 54.235 | 49.057 |
| 300 | baseline | 21451.152 | 1.000 | 0 | 23.108 | 21.462 |
| 300 | burst-cap | 5925.185 | 1.000 | 11710 | 103.284 | 95.584 |

With retry, the cap served every CSE request. CSE's batch finished 3.4-4.5 times later, and AIML p95 fell 47.1-72.4%.
