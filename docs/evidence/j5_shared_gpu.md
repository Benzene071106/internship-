# J5 was measured while somebody else used the GPU

Found on 23 December 2026. The memory column comes from J5's `gpu_samples.jsonl`, read on the DGX that day. The latencies are the committed ones.

**J5 has no valid verdict.** Its plan ([F2 v2](f2_v2_prereg.md)) says that a run is INVALID if another process used the GPU. The check at the time looked at the process list, which does not show other containers. GPU memory does. The FAIL that was reported for J5 stays on record, but it neither confirms nor refutes F2 v2. It is not a pass either.

Our server alone holds 159,142 MiB, and stood still in four other sweeps. During J5:

- A block of 14,388 MiB arrived at about 06:25 UTC on 21 December and stayed. It is the size of what is still on the GPU on 23 December (15,324 MiB, less 936 MiB for an empty GPU).
- Another 1.0 to 3.6 GB came and went in 18 of the 25 cells, counting the cell in which the block arrived.

| Cells | Number | Median error of the simulator | Measured over simulated | Slower than simulated by over 10% |
|---|---:|---:|---|---:|
| Tier A, first confirmation | 30 | 1.5% | 0.98 to 1.06 | 0 |
| Tier C, one-run test | 25 | 3.4% | 0.91 to 1.11 | 1 |
| J5, nothing beyond our server or the block | 7 | 3.2% | 0.92 to 1.04 | 0 |
| J5, more memory than that | 18 | 14.9% | 0.87 to 1.81 | 11 |

**What follows** (MODELED: the comparison is with the simulator, whose step costs were not fitted to these cells but which was seen next to them)

- Whoever used the extra memory probably computed, and slowed us down. The largest effects are at light load, where the simulator is otherwise at its best.
- The block alone probably does no harm: five of the seven calm cells had it. That supports [running beside it](shared_gpu_amendment.md).
- Two of the three misses of F2 v2, (1536, 576) at loads 1.0 and 1.5, are among the slowed cells. The third, (640, 512) at load 2.0, is not explained by this: the simulator expects an even larger value there.
- The F2 v3 bound was fitted on these cells too, so parts of it may be looser than they need to be. It stays frozen for J7. A later version should leave the 18 cells out.
- J7 shares the GPU with the same block. If its memory moves by more than 400 MiB, it is not scored.

| Prompt | Output | Requests in flight | Load | Memory, min MiB | Memory, max MiB | More than expected | Measured p95, s | Simulated, s | Ratio |
|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|
| 640 | 512 | 771 | 2.00 | 159,142 | 160,610 | yes | 125.78 | 144.94 | 0.87 |
| 1152 | 128 | 347 | 1.00 | 159,142 | 160,612 | yes | 21.20 | 17.59 | 1.21 |
| 2048 | 256 | 289 | 1.50 | 159,142 | 159,142 | no | 45.94 | 47.15 | 0.97 |
| 384 | 256 | 1040 | 1.50 | 159,142 | 160,610 | yes | 48.02 | 50.37 | 0.95 |
| 2048 | 256 | 96 | 0.50 | 159,142 | 160,612 | yes | 6.67 | 5.16 | 1.29 |
| 640 | 512 | 385 | 1.00 | 159,142 | 160,148 | yes | 11.11 | 10.43 | 1.07 |
| 640 | 512 | 578 | 1.50 | 159,142 | 160,150 | yes | 54.59 | 59.43 | 0.92 |
| 1152 | 128 | 173 | 0.50 | 159,142 | 160,150 | yes | 6.54 | 4.67 | 1.40 |
| 2048 | 256 | 386 | 2.00 | 159,142 | 159,142 | no | 61.10 | 63.06 | 0.97 |
| 384 | 256 | 1387 | 2.00 | 159,142 | 173,530 | yes | 89.54 | 97.19 | 0.92 |
| 1152 | 128 | 520 | 1.50 | 173,530 | 177,114 | yes | 39.65 | 40.49 | 0.98 |
| 1536 | 576 | 315 | 1.50 | 177,114 | 177,116 | yes | 89.84 | 67.11 | 1.34 |
| 640 | 512 | 193 | 0.50 | 173,530 | 177,120 | yes | 6.61 | 4.55 | 1.45 |
| 384 | 256 | 693 | 1.00 | 173,530 | 177,116 | yes | 13.29 | 12.01 | 1.11 |
| 1536 | 576 | 210 | 1.00 | 177,116 | 177,116 | yes | 22.65 | 14.19 | 1.60 |
| 384 | 256 | 520 | 0.75 | 177,116 | 177,116 | yes | 11.73 | 6.48 | 1.81 |
| 384 | 256 | 347 | 0.50 | 173,530 | 177,118 | yes | 6.96 | 4.60 | 1.51 |
| 2048 | 256 | 193 | 1.00 | 173,530 | 175,270 | yes | 18.61 | 17.61 | 1.06 |
| 1152 | 128 | 260 | 0.75 | 173,530 | 173,530 | no | 9.76 | 9.43 | 1.04 |
| 2048 | 256 | 144 | 0.75 | 173,530 | 175,000 | yes | 11.67 | 9.96 | 1.17 |
| 1536 | 576 | 105 | 0.50 | 173,530 | 174,538 | yes | 6.82 | 6.06 | 1.13 |
| 1536 | 576 | 158 | 0.75 | 173,530 | 173,530 | no | 9.30 | 8.94 | 1.04 |
| 1152 | 128 | 694 | 2.00 | 173,530 | 173,530 | no | 54.88 | 56.50 | 0.97 |
| 640 | 512 | 289 | 0.75 | 173,530 | 173,530 | no | 7.10 | 6.96 | 1.02 |
| 1536 | 576 | 421 | 2.00 | 173,530 | 173,530 | no | 77.58 | 84.18 | 0.92 |
