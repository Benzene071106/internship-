# B200 smoke test

Serves `Qwen/Qwen3-32B-FP8` with vLLM (falls back to `Qwen/Qwen3-14B` if the 32B fails to load), logs system RAM while it loads, runs a 4-level load test (16 / 64 / 128 / 256 concurrent requests) and reports where the knee is.

## Setup (once, no root)

```bash
python3 -m venv ~/venvs/ops && source ~/venvs/ops/bin/activate
pip install -U pip vllm aiohttp psutil nvidia-ml-py uvloop
mkdir -p ~/ops-smoke && cp smoke_test.sh loadtest.py ~/ops-smoke/
```

## Run

```bash
source ~/venvs/ops/bin/activate
cd ~/ops-smoke
tmux new -s smoke 'bash smoke_test.sh'          # or, without tmux:
nohup bash smoke_test.sh > smoke.out 2>&1 &
```

The first run downloads the model to `~/hf` (about 32 GB for the FP8 32B), so allow 20–40 minutes. Each load level takes about 75 s.

Useful options:

| Setting | Sample value | Effect |
|---|---|---|
| `RUN_BOTH=1` | `RUN_BOTH=1 bash smoke_test.sh` | also runs the 14B, to compare the two knees |
| `LEVELS` | `LEVELS=8,32,64,128,192,256` | different concurrency levels |
| `DURATION`, `WARMUP` | `DURATION=120` | longer, steadier measurement per level |
| `FORCE=1` | | runs even if the GPU already has memory in use (results may be wrong) |

## What you get (in `~/ops-smoke/<date-time>/`)

| File | Contents |
|---|---|
| `SUMMARY.md` | machine info, load time, peak RAM, the results table, the knee hint |
| `points_primary.csv` | one row per level: throughput, TTFT/ITL/e2e (mean, p50, p95), KV cache, waiting, preemptions, GPU util, clock, temperature, client and vLLM CPU, valid flag |
| `mem_primary.csv` | system RAM every second, while loading and running |
| `vllm_primary.log` | vLLM's own log (look here first if anything fails) |

## How to read it

- **Knee hint**: the first level where doubling the load adds under 10% throughput, or p95 TTFT is 3× the lowest level's.
- **`note = CPU-limited client`**: the client core was saturated while the GPU was not. That level measures your CPU, not the GPU, so do not use it in the curves.
- **Peak RAM close to the limit** (within ~2 GB) means the next run may be killed. Use the 14B, or ask for more RAM.
- **Exit 137 while loading** means the process was killed, almost always for lack of system RAM. The script then tries the fallback.
- **Knee not reached**: the GPU still had room at 256. Try `LEVELS=128,256,384,512` with `MAX_SEQS=512`, or keep the 32B and lengthen prompts.

## Copy the results to your laptop

From the B200, the simplest route is your home folder (NFS) plus whatever file transfer the lab terminal offers. If you have SSH access:

```bash
scp -r labuser-AI-31@<host>:~/ops-smoke/<date-time> ./results/b200/
```

## Full sweep and resume

Run \`bash b200/full_sweep.sh\` from the checkout with the B200 environment active.
Set \`CUDA_VISIBLE_DEVICES\` to a single GPU index or UUID and reuse \`OUT\` to
resume. The script writes \`manifest.json\` and timestamped run configuration
and server logs. Resume requires matching model, Git revision and levels,
with every level present and marked complete.

A complete shape can include invalid levels. The client records them in
\`invalid_reason\`, continues to the remaining levels, and returns exit code 2.
Use the root README's B200 conversion command to import valid levels for fitting.
