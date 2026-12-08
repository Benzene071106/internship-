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

| Setting | Example | Effect |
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

Run `bash b200/full_sweep.sh` from the checkout with the B200 environment active.
Set `CUDA_VISIBLE_DEVICES` to a single GPU index or UUID and reuse `OUT` to
resume. The script writes `manifest.json` and timestamped run configuration
and server logs. Resume requires matching model, Git revision and levels,
with every level present and marked complete.

A complete shape can include invalid levels. The client records them in
`invalid_reason`, continues to the remaining levels, and returns exit code 2.
Use the root README's B200 conversion command to import valid levels for fitting.

## After Stage 0 on the DGX

Run these blocks only after the Stage 0 `sweep` tmux session has exited. A
`SWEEP_DONE` line in the older runner does not by itself prove every shape
finished. Check that all four CSVs exist and have the expected eight data rows.

```bash
(
  set -euo pipefail
  if tmux has-session -t '=sweep' 2>/dev/null; then
    echo 'Stage 0 is still running' >&2
    exit 1
  fi
  grep -F 'SWEEP_DONE ' "$HOME/sweep.out" | tail -n 1
  for shape in p256_o64 p256_o512 p2048_o64 p2048_o512; do
    csv="$HOME/sweeps/full1/points_$shape.csv"
    test -s "$csv"
    awk 'END { printf "%d data rows in %s\n", NR-1, FILENAME; exit (NR != 9) }' "$csv"
  done
  cd "$HOME/internship-"
  test -z "$(git status --porcelain)"
  git fetch origin
  if git show-ref --verify --quiet refs/heads/main; then
    git switch main
  else
    git switch --track -c main origin/main
  fi
  git pull --ff-only origin main
  out=$(mktemp -d "$HOME/sweeps/full1_import_XXXXXX")
  "$HOME/venvs/ops/bin/python" -m twinpipe import-b200 \
    --points "$HOME"/sweeps/full1/points_*.csv --out "$out"
  ls -lh "$out/sweep_points.csv" "$out/sweep_config.json"
)
```

Expect `imported N B200 points ... (skipped M rows)` and two files in the new
output directory. The original `full1` CSVs stay in place. Older rows use the
marked ITL mean fallback. The import requires the existing TwinPipe Python
dependencies in `~/venvs/ops`.

Download only the two raw traces, about 197 MB combined at the pinned
[BurstGPT dataset revision](https://huggingface.co/datasets/lzzmm/BurstGPT/tree/46208e6e8f710e67660d98d986e31276f623678b/data).
Run this separately from the diagnostic so network and disk activity cannot
affect the measurements.

```bash
(
  set -euo pipefail
  dest="$HOME/data/burstgpt"
  mkdir -p "$dest"
  df -h "$dest"
  args=(lzzmm/BurstGPT data/BurstGPT_1.csv data/BurstGPT_2.csv
        --repo-type dataset --revision 46208e6e8f710e67660d98d986e31276f623678b
        --local-dir "$dest" --max-workers 1)
  hf="$HOME/venvs/ops/bin/hf"
  nice -n 10 ionice -c 3 "$hf" download "${args[@]}" --dry-run
  nice -n 10 ionice -c 3 "$hf" download "${args[@]}"
  test -s "$dest/data/BurstGPT_1.csv" && test -s "$dest/data/BurstGPT_2.csv" || exit 1
  ls -lh "$dest/data/BurstGPT_1.csv" "$dest/data/BurstGPT_2.csv"
  du -sh "$dest"
)
```

### Diagnose the throughput dip

After the diagnosis branch is reviewed and available in the DGX checkout,
activate the existing environment and start the script in tmux:

```bash
cd "$HOME/internship-"
tmux new -s diagnose-dip 'source ~/venvs/ops/bin/activate && export PIP_USER=0 && bash b200/diagnose_dip.sh'
```

The script prints a fresh directory under `~/sweeps/diagnostics` and runs
128, 256 and 384 concurrent requests for 180 seconds each, following a
30-second warmup, for shape `256:64`. A leaves the token budget at the
vLLM default. B requests `--max-num-batched-tokens 8192`. The next arm starts
only after the prior arm finishes successfully and releases the server.

Each arm has a `points_p256_o64.csv` and timestamped config and vLLM logs.

Each arm sends streaming completions. Its points CSV keeps vLLM histogram
columns such as `ttft_p95_s` and `itl_p95_s`, and adds measured `*_s_client`
percentiles and sample counts. Compare `ttft_p95_s_client` with `ttft_p95_s`
to see how the server's bucket interpolation affects the reported tail.

`requests_p256_o64.csv` contains one row per stream attempt, including warmup,
drain, and failures. `in_measurement_window` marks completions used for the
level statistics. TTFT runs from sending the request to receiving the first
non-empty text chunk. Per-request ITL is the time between first and last text
chunks divided by the server-reported completion token count minus one.
A missing usage count or fewer than two text chunks leaves ITL blank. SSE
chunks can group multiple tokens, so ITL is a per-request average. Request
rows contain timings and counts only.

`twinpipe import-b200` uses the client TTFT and ITL for streaming rows and
skips rows without those client percentiles. Non-streaming Stage 0 imports
still use the existing histogram and legacy ITL mean fallback.


Compare `out_tok_per_s_server`, `itl_p95_s`, `gpu_clock_avg` and
`gpu_mem_clock_avg`. `gpu_clock_reasons` maps hexadecimal NVML bitmasks to
the sample count in each measurement window. `0x0` means no
active reason. `gpu_clock_reason_samples=0` means telemetry was unavailable.
See the [NVML bitmask definitions](https://docs.nvidia.com/deploy/nvml-api/latest/api/group__nvmlClocksEventReasons.html).

Check the effective `max_num_batched_tokens` in the original Stage 0 log
and the two new `vllm_*.log` files. [vLLM 0.11.1](https://github.com/vllm-project/vllm/blob/v0.11.1/vllm/engine/arg_utils.py)
can already default to 8192 on the B200. If both arms resolve to 8192,
treat the comparison as a repeatability check. A different approved token
budget would be needed to test the scheduler hypothesis.

## Night Queue (DGX)

Run from the checkout after Stage 0 completes. Set `MAX_BATCHED_TOKENS` in
the environment to the value selected by the diagnosis. All five jobs use the
same vLLM server and pin the model, sequence and context limits, and GPU memory
utilization to Stage 0. The queue retries an interrupted step after a server
exit, with at most two server restarts per night.

```bash
cd "$HOME/internship-"
source "$HOME/venvs/ops/bin/activate"
DRY_RUN=1 python -m b200.night_queue --plan
DRY_RUN=1 python -m b200.night_queue   # 16:45 GPU smoke check
python -m b200.night_queue             # full overnight run
```

`--plan` prints the schedule without starting a process, touching a GPU, or
creating an output directory. The smoke runs one level per job at a
30-second target, with four ABAB arms at 10 req/s for gateway acceptance. Native
`vllm bench serve` jobs approximate their target with a request count, so their
wall time depends on arrivals and completion. The plan excludes server startup
and drain time.

The ordered job list is `b200/queues/tonight.txt`. The default directory is
`~/sweeps/night-YYYY-MM-DD` (IST; the date rolls at noon for overnight resume),
with `-dry-run` appended for the smoke. To resume a specific queue, run the same
command with `--out /path/to/night-YYYY-MM-DD` and identical settings. Inspect
`STATUS.md` and `queue_manifest.json` for failures and progress. A failed job
leaves its logs and the queue moves on. Later invocations skip completed jobs
and steps. Incomplete steps get new attempt directories. Open-loop skips if
the sweep fails or there is no usable rate for a shape.

The queue publishes small result files to the `results` branch after each job
and every 15 minutes during a job. Git uses the machine's configured credential
helper. A publish failure leaves the local queue running. Set `OPS_PUBLISH=0`
to disable publication. For a manual attempt use
`bash b200/publish_results.sh "$OUT"`. An optional `OPS_HC_URL` receives
five-minute and end-of-queue heartbeats and a `/fail` call on job failure.

Client TTFT, ITL, and E2E include successful requests started during the
measurement window, including requests completed during drain. Throughput
is based on completions within the timed window. vLLM histograms are
instance-wide and bucketed. The benchmark drains warmup traffic before taking
the baseline and publishes histogram deltas only after another verified idle
snapshot when the E2E histogram count agrees with client completions. This
requires an exclusive vLLM instance. Bucket precision is unchanged.

`kv_capacity_seqs` uses the token count in the vLLM startup log divided by the
shape's maximum tokens per request. `beyond_kv_capacity=True` identifies a wall
measurement. These levels continue and remain in the raw CSV even if invalid.
The importer preserves the flag for usable wall measurements, and steady-state
curve fitting excludes flagged points. Preemptions use the vLLM counter delta
over the timed window.
