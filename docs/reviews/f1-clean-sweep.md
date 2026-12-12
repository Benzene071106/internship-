# Separate F1 clean-sweep collector

This review branch adds a separate acquisition job. Its evidence can be reviewed against [PR #8](https://github.com/Benzene071106/internship-/pull/8). Keep the existing overnight queue file and its shared server settings for that queue.

On a laptop, inspect the Tier A plan:

```bash
python -m b200.f1_clean_sweep --plan --kv-cache-tokens 477504
```

The published `f294948` dry-run startup reported 477,504 KV tokens at max_num_seqs=512. The estimated Tier A plan requires a maximum of 1990 sequence slots. Actual runtime capacity is read from the new dedicated server and the grid is saved before the first cell. If the approved limit is insufficient, the acquisition stops with the plan retained.

The operator must separately approve the execution commit, assigned GPU and clean allocation. On the approved clean checkout that matches fetched main, provide a new output directory and the approved settings:

```bash
python -m b200.f1_clean_sweep --gpu-index 0 --max-seqs 1990 \
  --allocation APPROVED_SLOT_ID --out "$HOME/sweeps/f1-clean-a"
```

The launcher checks three idle samples five seconds apart (memory ≤954 MiB, utilization <5%), uses the existing shell server wrapper with a separate sequence limit, and collects the predefined 30 streaming cells. Acquisition plans 2 h 15 min plus startup, preflight and drains. Each cell records the exact command, loadtest log, point CSV, raw streaming request CSV and before/after drain state. Light GPU inventory and compute-process snapshots are retained during acquisition. Process IDs may be opaque on a shared container, so correlate samples with the approved allocation and reviewed process evidence before treating a run as clean.

A failed or interrupted cell leaves the entire run INCOMPLETE with raw files intact. A new attempt uses a new output directory. COMPLETE describes acquisition only, and the integrity review remains pending. This job has no F1 scorer and produces no model verdict.

Tier B is a separately approved continuation, using `--tier B --tier-a-manifest <path>` with the same reviewed commit, GPU, server limit and measured KV capacity. It requires another fresh idle gate and continued neighbour-free evidence. If Tier B is planned, review both offline grids before choosing the common server sequence limit. Do not start it when the clean slot cannot continue.
