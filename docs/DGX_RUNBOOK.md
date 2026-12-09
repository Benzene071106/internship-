# DGX queue launch checklist

Harshit runs these commands in Bash on the DGX after reviewing the commit and confirming the slot. Paste one short line at a time. The example uses reviewed commit `c999da3` and GPU index `0`. Check the assigned index before continuing. If any verification fails, stop the launch.

## 1. Start a dedicated tmux session and verify the remote

```bash
tmux -L ops-c999da3 new-session -s ops
cd ~/internship-
want=https://github.com/Benzene071106/internship-
url=$(git remote get-url origin)
push_url=$(git remote get-url --push origin)
test "${url%.git}" = "$want" && test "${push_url%.git}" = "$want"
```

The final command must exit 0. A fork, SSH URL, credential-bearing URL, or unexpected push URL fails this check. Keep remote variables out of terminal output.

## 2. Configure an in-memory credential cache in this session

Use a fine-grained credential for the reviewed repository. Enter it only at the hidden prompt.

```bash
set +x
export GIT_CONFIG_COUNT=2
export GIT_CONFIG_KEY_0=credential.helper GIT_CONFIG_VALUE_0=
export GIT_CONFIG_KEY_1=credential.helper
export GIT_CONFIG_VALUE_1='cache --timeout=43200'
read -r -p 'GitHub username: ' gh_user
read -r -s -p 'GitHub token: ' gh_pat
printf '\n'
{
  printf 'protocol=https\nhost=github.com\n'
  printf 'username=%s\npassword=%s\n\n' "$gh_user" "$gh_pat"
} | git credential approve
unset gh_user gh_pat
```

## 3. Use the detached worktree

```bash
git fetch origin main
review=c999da3ad8e2a8ec4796f8d2e614f8f3969f7696
test "$(git rev-parse FETCH_HEAD)" = "$review"
git worktree add --detach ~/run-c999da3 "$review"
cd ~/run-c999da3
test "$(git rev-parse HEAD)" = "$review"
test -z "$(git status --porcelain)"
source ~/venvs/ops/bin/activate
export PIP_USER=0 CUDA_VISIBLE_DEVICES=0
unset FORCE
```

If the worktree already exists, enter it and run the same HEAD and status checks. The queue requires the reviewed commit to match fetched main. If main advanced, stop and request a newly reviewed launch commit. Use only the dedicated worktree for this run.

## 4. Require three consecutive idle samples

Paste the function one line at a time. Memory is reported in MiB. The last allowed integer reading is 953 MiB, below one decimal GB. Utilization must be strictly below 5%. Every sample is printed for the run evidence.

```bash
gpu_idle() {
  for i in 1 2 3; do
    opts=--format=csv,noheader,nounits
    gpu=$CUDA_VISIBLE_DEVICES
    query=--query-gpu=memory.used,utilization.gpu
    sample=$(nvidia-smi -i "$gpu" "$query" "$opts") || return 1
    printf '%s IST %s\n' "$(TZ=Asia/Kolkata date +%T)" "$sample"
    numeric='^[[:space:]]*[0-9]+[[:space:]]*$'
    awk -F, -v n="$numeric" '
      NF==2 && $1~n && $2~n && $1<954 && $2<5 {ok=1}
      END {exit !(NR==1 && ok)}
    ' \
      <<< "$sample" || return 1
    if [ "$i" -lt 3 ]; then sleep 5; fi
  done
}
gpu_idle
```

Check that each GPU field is numeric. If any query fails, a sample is busy, or a field is unavailable, wait for an idle slot. Launch without `FORCE`. Three idle samples establish startup conditions only. Retain neighbour-load evidence during measurement. Use an administrator-approved slot or capture per-process GPU activity if visible. Total utilization while vLLM is running cannot distinguish your process from a neighbour.

## 5. Dry run, then real run

Use the same reviewed worktree and same model and batch settings throughout. Select a new output directory for each run and record both paths. Use `Ctrl-b d` to detach.

```bash
DRY_RUN=1 python -m b200.night_queue --plan
dry_out=$HOME/sweeps/dry-c999da3-$(date +%Y%m%d)
test ! -e "$dry_out" && gpu_idle && \
  DRY_RUN=1 OUT="$dry_out" python -m b200.night_queue
cat "$dry_out/STATUS.md"
```

Inspect the dry run's job statuses, controls, and logs. Start the real queue only when those checks satisfy the reviewed launch criteria.

```bash
python -m b200.night_queue --plan
real_out=$HOME/sweeps/night-c999da3-$(date +%Y%m%d)
test ! -e "$real_out" && gpu_idle && \
  DRY_RUN=0 OUT="$real_out" python -m b200.night_queue
cat "$real_out/STATUS.md"
```

## 6. Reattach or resume

```bash
tmux -L ops-c999da3 attach-session -t ops
```

If the queue is still running, monitor the existing session. If it stopped, check the recorded `STATUS.md` and confirm the old queue is no longer running. Recreate the credential-cache session if it expired or the container restarted. Reuse the same detached checkout, exact OUT path, dry-run flag, device, and batch settings. The example resumes the real queue using the retained shell variable. If starting a new shell, repeat the setup in steps 2 through 4 without creating another worktree, and set `real_out` to the exact recorded path.

```bash
cd ~/run-c999da3
test "$(git rev-parse HEAD)" = "$review"
test -z "$(git status --porcelain)"
test -f "$real_out/queue_manifest.json" && gpu_idle && \
  DRY_RUN=0 OUT="$real_out" python -m b200.night_queue
```

After publication has finished, clear the in-memory cache and its overrides.

```bash
git credential-cache exit
unset GIT_CONFIG_COUNT GIT_CONFIG_KEY_0 GIT_CONFIG_VALUE_0
unset GIT_CONFIG_KEY_1 GIT_CONFIG_VALUE_1
```
