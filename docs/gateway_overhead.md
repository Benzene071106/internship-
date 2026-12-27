# What the Gateway costs

**MEASURED** on 22 December 2026 on a two-core cloud VM, with a mock in place of vLLM. The load generator, the mock and the Gateway shared the machine. This is the cost of the Gateway's own code, not of a network or a GPU.

| Requests in flight | Requests per second | Added to TTFT p95 (median of 3 pairs, range) | Gateway CPU |
|---:|---:|---:|---:|
| 16, streamed | 8 | 0.75 ms (0.56 to 1.57) | 6% of a core |
| 64, streamed | 33 | 1.11 ms (0.84 to 1.25) | 16% of a core |
| 64, not streamed | 33 | 1.24 ms (1.11 to 1.33) | 14% of a core |

Throughput and the time between tokens did not change measurably, and memory stayed at 54 to 56 MiB.

The project's budget is under 5 ms at p99. That was measured separately, see below. An [earlier run](gateway_decode_cost.md) at 128 streams on a laptop used about a third of a core.

```bash
python bench/gateway_overhead.py --levels 16,64 --repeats 3 --out out/overhead.json
```

Each request had 64 output tokens in pieces of 1 to 4, one piece about every 75 ms. Each pair sent the same requests directly and through the Gateway, in alternating order. Authentication and tracing were off.

## p99, and the cost of the security features

**MEASURED** on 22 December 2026, on a four-core cloud VM with a mock, in one run of 110 seconds. Requests arrived at random times, 45 per second in total, and each went by chance to the mock itself or to one of two Gateways, about 1,650 requests each.

| Added to the first token | p50 | p95 | p99 (95% interval) |
|---|---:|---:|---:|
| `auth: off` | 1.26 ms | 1.73 ms | 2.67 ms (2.09 to 3.52) |
| Keys, budgets, cache salt and usage in every piece | 1.37 ms | 1.78 ms | 2.59 ms (2.09 to 3.20) |

So the 5 ms budget holds at this load of about 15 requests per second for each Gateway. It has not been shown for higher loads, for OIDC tokens, or on the DGX. The security features cost about 0.1 ms at the median and nothing measurable at p99.

```bash
python bench/gateway_p99.py --rate 45 --seconds 110
```
