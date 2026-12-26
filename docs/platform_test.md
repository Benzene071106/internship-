# Platform test: load, crowds and a soak

What does the platform carry, does it leak, and are its books right after things broke? Two Gateways share their limits in PostgreSQL, in front of two mock vLLM servers.

**Label: SIMULATED.** vLLM is a mock without a GPU, and clients, mock servers, Gateways and database share one machine. The numbers are about this software on that machine. They say nothing about a DGX.

```bash
python -m stress.platform_test load                  # about 4 minutes
python -m stress.platform_test clients               # about 2 minutes
python -m stress.platform_test soak --minutes 1440   # a day; the default is 10 minutes
```

## Pass marks, written before the runs

| Part | What happens | Passes if |
|---|---|---|
| `load` | Requests per second go up in steps, straight to the mock, through one Gateway, and through two | No request is left over in a Gateway at the end. The rate is a measurement, not a pass mark. |
| `clients` | 500, 1,000, 2,000 and 4,000 clients wait for a 20-second answer at the same time | Every client gets its whole answer, all of them were connected at once, and nothing is left over |
| `soak` | 24 clients of two teams, some hang up. Every minute or so a Gateway is killed, a vLLM server stops for 5 s, or the database stops or hangs for 5 s. | Every request has exactly one row in the log, with the same outcome and tokens, except those that ran in a killed Gateway. The database and the logs agree on the tokens. Memory of the Gateway that is never stopped grows by less than 32 MiB. The platform is healthy again within a minute each time. |

A step of `load` counts as carried if under 1% of the requests fail and the first token takes under 1 s at p95.

## Results

25 December 2026, a cloud container with 4 CPUs. The marks were written after a 90-second trial of the soak, which passed.

### Load: PASS

First token at p95. No request failed at any step. Data: [`platform_load.json`](evidence/platform_load.json).

| Requests per second | Straight to the mock | One Gateway | Two Gateways |
|---:|---:|---:|---:|
| 100 | 1 ms | 5 ms | 5 ms |
| 200 | 1 ms | 9 ms | 5 ms |
| 400 | 1 ms | 30 ms | 10 ms |
| 600 | 1 ms | 574 ms | 26 ms |
| 800 | 1 ms | 1051 ms | 132 ms |

- **One Gateway carries 600 requests per second here, but 400 with ease.** At 600 the first token already takes 0.6 s, and at 800 it misses the mark of 1 s.
- **Two carry at least 800**, the highest step. At 600 they are 22 times faster than one.
- Clients, mock servers and database use the same 4 CPUs, so a Gateway with a machine of its own can do more. For comparison: the largest [flood measured on the B200](evidence/dgx_fairness_distinct.md) offered 360 requests per second.

### Clients: PASS, after a repair

Data: [`platform_clients.json`](evidence/platform_clients.json).

| Clients at once | Whole answers | First token, p95 | Memory per client, both Gateways |
|---:|---:|---:|---:|
| 500 | 500 | 5 ms | 27 KiB |
| 1,000 | 1,000 | 15 ms | 30 KiB |
| 2,000 | 2,000 | 237 ms | 32 KiB |
| 4,000 | 4,000 | 544 ms | 33 KiB |

**What it found.** Every request holds two sockets in the Gateway, and many Linux shells allow a process 1,024 open files. With that limit 516 of 1,500 clients got a 502. The Gateway now raises its own limit when it starts, and all 1,500 got their answer. The number of open files returns to 45 for each Gateway after 1,500 and after 4,000 clients, so none are left behind.

### Soak: PASS on the second run

50 minutes, 80,517 requests, 38 outages: a Gateway killed 10 times, a vLLM server stopped 10 times, the database stopped 9 times and frozen 9 times. Data: [`platform_soak.json`](evidence/platform_soak.json).

| Question | Answer |
|---|---|
| Does every request have exactly one log row, with the same outcome and tokens? | Yes, except the 97 that ran in a Gateway when it was killed. The twin sees a hole at each of the 10 kills. |
| Do the logs and the database agree on the tokens? | Yes: 351,780 in both |
| How long until all was healthy again? | At most 1.3 s after the part was started again |
| Did memory grow in the Gateway that is never stopped? | From 59 to 63 MiB, within the mark of 32. **Open:** 4 MiB in 40 minutes could still be a slow leak. 67,000 ordinary requests in a separate check moved it by 1 MiB, so ordinary traffic does not cause it. Only a day can tell. |

**The first run failed:** 7 of 80,511 requests had no matching row. The fault was in the test, which read a row before its client had noted the answer. Comparing 20 times a second made it worse (5 of 1,758 in one minute), and after the repair the same setting gave none of 1,771.

### Eight hours on real vLLM: planned

`stress/long_soak.py` is to answer the open question about memory on the DGX. [Plan and pass marks](evidence/long_soak_prereg.md).

**Found while preparing it, and fixed:** vLLM's web server closes a connection after 5 s without a request, and the Gateway kept such connections for 15 s. A request that was sent at the moment of closing got a 502. In a test aimed at that moment, against the same web server (uvicorn), 97 of 2,000 requests failed. The Gateway now drops idle connections after 3 s, and none of 2,000 failed. The mock servers of the other tests never close a connection, so no earlier test could show it.

## Not covered

- **24 to 72 hours, and seven days.** The command can do it; nobody has let it run that long. A slow leak needs that.
- Real networks, several machines, a real vLLM, and different models and prompt lengths. See [the GPU tests](holiday_tests.md).
- Attacks are in [their own tests](security_tests.md), incidents in the [incident drill](evidence/incident_drill.md), and failures of single parts in [When a server dies](high_availability.md).
