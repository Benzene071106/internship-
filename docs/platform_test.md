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

The runs are going on. The marks were written after a 90-second trial of the soak, which passed.

## Not covered

- **24 to 72 hours, and seven days.** The command can do it; nobody has let it run that long. A slow leak needs that.
- Real networks, several machines, a real vLLM, and different models and prompt lengths. See [the GPU tests](holiday_tests.md).
- Attacks are in [their own tests](security_tests.md), incidents in the [incident drill](evidence/incident_drill.md), and failures of single parts in [When a server dies](high_availability.md).
