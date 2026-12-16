# T4 sweep provenance

Kaggle notebook, Tesla T4, Qwen/Qwen2.5-0.5B-Instruct, vLLM 0.10.2 (V0 engine), float16, repo commit 41e14f2. Not B200. Four shapes (prompt 256 or 2048 by output 64 or 512) at concurrency 16, 32, 64 and 128, 60 s windows, closed loop, streaming. All 16 points completed with 0 errors. Source archive SHA-256 starts f20546660df4e4d1; per-request CSVs and the 29 MB server log are not committed.

Two facts a reader needs:

- `kv_capacity_seqs` was empty in the CSVs because the V0 engine logs KV capacity only as "Maximum concurrency" ([line](kv_capacity_line.txt)). `twin/t4_refit.py` derives the capacity from that line and records `kv_capacity_source` in the manifest it reports.
- That derived capacity (about 875,000 tokens) is far above the tested concurrency, so no point is KV-saturated. This sweep exercises queueing only, not KV pressure.

An earlier run with the same notebook returned HTTP 400 for every request (the V0 engine rejects the `cache_salt` field) and produced no data; that run is not used.
