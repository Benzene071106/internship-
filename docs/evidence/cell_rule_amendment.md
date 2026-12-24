# Amendment: J7 and J8 are judged cell by cell

Decided by Tiwari on 23 December 2026 at 15:07 IST, and written before any latency of J7 or J8 was read. It applies to J7 and J8 only.

**Why.** Under the first rule a visitor in one cell voids a whole run. Someone else used the GPU in 1 of the 25 cells of J7 (`j7-d5050e2`) and in 5 of the first 21 cells of J8 (`j8-5fb5fa3`, still running at the time). A run of more than two hours without a visitor is unlikely on this machine.

**The rule.** Only GPU memory and the run records decide which cells count, never a latency.

1. A cell counts if every memory sample taken during it is within 400 MiB of the others, and within 400 MiB of what the GPU held when that run started plus the 158,206 MiB of our own server. It needs at least 40 samples.
2. If someone else computed just before a cell (`others_computed`), that cell and the one before it do not count.
3. Every GPU process that `nvidia-smi` lists during a cell must be the vLLM server of that run, by the process IDs in that run's own server log. Otherwise the cell does not count.
4. Cells that do not count are measured again, with the same shape, load, seed and server settings (`scripts/fill_cells.sh`).
5. For each cell the **first** measurement that counts is used, by the start time of its run. A later one never replaces it.
6. If an undisturbed cell failed by itself, nothing is scored.
7. `python -m b200.clean_cells --out <folder> <runs>` puts the counting cells into one folder and lists what was left out and why. The scorers then run on that folder, once each.

**J9 too.** Added on 23 December 2026 at 22:50 IST, before any cell of J9 was run: the same rule applies to J9.

**Corrected on 24 December 2026, before any latency was read.** The first scoring attempt refused both tests: the older whole-run check saw two process IDs per test, because the cells come from two starts of our server. Point 3 is new and replaces that comparison. It is stricter for a single run, and it still refuses an outside process.

**What does not change.** Predictions, cells, seeds, scorers, pass marks and the two sealed shapes of J8.

**How to report it.** "Measured beside 15 GB held by another tenant, judged cell by cell under a rule changed after the runs had started and before any result was read." Under the first rule J7 is INVALID, and that is said next to the result.

**What this cannot see.** The same as before: a visitor who computes without changing the memory, or who comes and goes between two samples 5 s apart. Cells of one test now come from more than one start of the server.
