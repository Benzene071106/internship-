# Two Gateways on real vLLM: plan

**Written on 27 December 2026, before the run. Not run yet.** [high_availability.md](high_availability.md) has only numbers with fake model servers. This test repeats the same faults in front of the real model on the DGX.

```bash
bash scripts/ha_gpu.sh --base URL --model NAME --pid PID --vllm-log FILE --out DIR
```

It uses a vLLM that is already running, with `max_num_seqs` 512 and nobody else's requests, and takes about 10 to 15 minutes. It installs asyncpg and the PostgreSQL 16 programs (package pixeltable-pgserver) in `~/ha-postgres`, without root, from versions fixed by hash. It needs the internet for that the first time. `DIR/result.json` is written only when all rounds are complete.

## What it cannot show

Everything runs on one machine, with one GPU and one vLLM. So this is **no proof of several servers**: no machine fails, no network is cut, and vLLM is not killed. Between the Gateways and vLLM stand two small relays that count the requests running at once. Each Gateway sees the relays as two model servers, but both lead to the same one.

## Rounds

64 steady clients and 14 clients of a team that may run 8 requests at a time send prompts of about 250 words and ask for 128 tokens. Three rounds, each with a new database and new Gateways:

1. Nothing fails.
2. Both Gateways are replaced, one after the other.
3. One Gateway is killed.
4. The database is killed.
5. The database's disk is lost, and it is restored from the running backup.

## Pass marks

Fixed before the run. PASS needs all of them in all three rounds.

| Check | Limit |
|---|---:|
| Requests lost, in every step but the killed Gateway | 0 |
| Requests lost when a Gateway is killed | at most 72 (one for each steady client and each slot of the limited team) |
| Requests of the limited team at once | 8, and it must reach 8 |
| The same while the database is away or returning | 12 |
| Time until a killed Gateway's slots are free | 20 s |
| Answers per second while the database is away, and while it is restored | at least 80% of the rate when nothing fails |
| Exit code of both replaced Gateways | 0 |
| After the restore | limits shared again within 30 s, no counted token missing |

A refusal by the limit (429) and a refused connection that the client tries again are not losses. The slowest answer of each step is only reported.
