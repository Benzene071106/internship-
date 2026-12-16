# KV-capped T4 sweep provenance

**MEASURED** on a Kaggle Tesla T4 with Qwen2.5-0.5B-Instruct and vLLM 0.10.2 using the V0 engine. Version 5 of the notebook forced the GPU KV cache to 1024 blocks (16,384 tokens) and stripped `cache_salt` from requests for the V0 engine. The [manifest](manifest.json) records the run settings. The [KV capacity line](kv_capacity_line.txt) is the rounded figure emitted by vLLM.

Source archive: `t4_kvpressure_sweep.zip`. SHA-256 `d9dceec50d4a01e09ca807f067e561caa797bace3091ae000409ae1a10a6d579`. This directory retains the four aggregate point CSVs, the source manifest and the capacity line. Per-request CSVs and the complete server log remain in the source archive.

Run the existing refit against the original archive from the repository root:

```sh
PYTHONPATH=. python -m twin.t4_refit <zip> --out-dir docs/evidence/t4_kvpressure
```

The **MODELED** leave-one-shape-out result on these **MEASURED** T4 points was **FAIL** at 97.85% median TTFT p95 APE. At the 3 s SLO, the held-out calls were 11 caught, 0 missed, 3 false alarms and 2 correct clear across 16 points. The [reference and stress comparison](../t4_review_findings.md#kv-capped-form-check) keeps these findings separate from the B200 evidence.
