# DGX day, 23 December 2026

What to run, in which order, and what to do if the GPU is taken. The DGX is reachable only from the college network.

**Rules that do not bend:** never `FORCE=1`, never a looser gate, never a dummy GPU process. Stop only programs that we started, by PID. Leave `~/f3-run`, `~/phase2-run`, `~/j5-run` and `~/j7-run` alone. Score every test once.

## 1. Look first (5 min)

```bash
source ~/venvs/ops/bin/activate
git clone -q https://github.com/Benzene071106/internship- ~/day-run && cd ~/day-run
git checkout -q origin/phase3/dgx-day
bash monitoring/dgx/status.sh
```

## 2. Rehearse without the GPU (5 min)

This uses a stand-in for vLLM. It shows that Python packages, Prometheus and Alertmanager are in place. The result says `NOT SCORED`, and that is right.

```bash
python3 -m stress.scorecard_gpu --rehearse --scale 0.03 --out /tmp/rehearsal-$$ 2>&1 | tail -30
```

## 3. Decide

| The GPU shows | Do |
|---|---|
| 954 MiB or less | **J7 starts by itself.** Its log says so within a few minutes. Go to A. |
| More, and someone owns it | Ask the owner or the lab to free it. Go to B while you wait. |

J7 gives up on **Thursday 24 December at about 15:16**. After that its queue must be started again.

### A. The GPU is free

| Order | Job | Time | Needs |
|---|---|---|---|
| 1 | **J7**, the test of F2 v3 | about 2.5 h, starts by itself | nothing |
| 2 | Score J7, once | 5 min | `COMPLETE` in its manifest |
| 3 | **Fault scorecard on the GPU** | about 1 h 55 min | GPU at most 2,048 MiB used |
| 4 | **J8**, the open-loop test of F1 | about 2 h 40 min, overnight | merged plan, tag `j8-approved`, a GPU at 954 MiB or less |

Once J7 has started, main may change again: the J8 plan and the J0 to J5 results can be merged.

Score J7:

```bash
cd ~/score-run && git fetch -q origin --tags && git checkout -q j7-approved
python3 scripts/f2_v3_score.py ~/sweeps/j7-* --json-out ~/f2_v3_score.json
```

Fault scorecard ([plan](scorecard_gpu.md)):

```bash
cd ~/day-run && sha=$(git rev-parse --short=7 HEAD)
nohup setsid python3 -m stress.scorecard_gpu --out ~/sweeps/scorecard-gpu-$sha > ~/scorecard_gpu.log 2>&1 < /dev/null &
tail -f ~/scorecard_gpu.log
```

To stop it early, `kill <PID>` of the `stress.scorecard_gpu` process. It then stops its own vLLM too. A stopped run has no score.

J8, after its plan is on main and the tag is on that commit:

```bash
git clone -q https://github.com/Benzene071106/internship- ~/j8-run && cd ~/j8-run
nohup setsid bash scripts/queue_open_loop.sh "$(ls -d ~/sweeps/j7-*)" > ~/j8_queue.log 2>&1 < /dev/null &
```

### B. Someone holds the GPU

The fault scorecard can still run, in the [functional mode](gpu_session.md#functional-mode) for a shared GPU. It needs 90,000 MiB free, takes 45% of the memory, and proves nothing about speed. **Agree on it with whoever holds the GPU first.** It must start before about 15:20, because functional runs end by 17:30. J7 cannot start while it runs.

```bash
cd ~/day-run && sha=$(git rev-parse --short=7 HEAD)
nohup setsid python3 -m stress.scorecard_gpu --functional --out ~/sweeps/functional-scorecard-$sha > ~/scorecard_gpu.log 2>&1 < /dev/null &
tail -f ~/scorecard_gpu.log
```

If the GPU is freed in the evening, J7 starts by itself.

## 4. Without the GPU, at any time

**New GPU exporter.** The running one does not report XID errors. Find the PID of ours, stop that one only, and start the new one:

```bash
pgrep -af nvml_exporter
kill <PID>
cd ~/day-run && nohup setsid python3 -m exporter.nvml_exporter > ~/nvml_exporter.log 2>&1 < /dev/null &
sleep 3; curl -s 127.0.0.1:9400/metrics | grep -E "nvml_gpu_readable|xid"
```

Then the two new GPU rules can go into Grafana.

**Bring the F3, J1, J2 and J5 results home.** They exist only on the DGX. This packs small result files, with checksums and without raw requests:

```bash
cd ~/sweeps && find onerun-* phase2-* j5-* j7-* -type f -size -2M \( -name '*.json' -o -name '*.md' -o -name 'point.csv' \) \
  ! -path '*/server/*' -print0 2>/dev/null | sort -z | tar --null -T - -czf ~/results-20261223.tar.gz
sha256sum ~/results-20261223.tar.gz && du -h ~/results-20261223.tar.gz
```

Download it with the browser, or push it to a branch from the DGX. If you push, type the login yourself.

**Do the metric names match?** While any vLLM of ours is serving, this must print five lines. The alerts depend on them:

```bash
curl -s 127.0.0.1:8000/metrics | grep -E "^vllm:(num_requests_running|num_requests_waiting|generation_tokens_total|kv_cache_usage_perc|prompt_tokens_total)[{ ]"
```

## 5. Before you leave

- `bash monitoring/dgx/status.sh` once more, and keep the output.
- J7 or J8 may run on without you. Nothing else of ours should be left running.
- Log out of the terminal.
