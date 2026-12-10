# DGX queue launch checklist

Harshit runs these commands in Bash on the DGX after reviewing the commit and confirming the slot. Paste one short line at a time. Set the reviewed commit once from Harshit's explicit `queue-ready <hash>` approval. The example uses GPU index `0`. Check the assigned index before continuing. If any verification fails, stop the launch.

## 1. Start a dedicated tmux session and verify the remote

```bash
tmux -L ops-queue new-session -s ops
cd ~/internship-
want=https://github.com/Benzene071106/internship-
url=$(git remote get-url origin)
push_url=$(git remote get-url --push origin)
test "${url%.git}" = "$want" || exit 1
test "${push_url%.git}" = "$want" || exit 1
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
read -r -p "Paste Harshit's queue-ready message: " tag REVIEW_HASH rest
test "$tag" = queue-ready && test -z "$rest" || exit 1
[[ $REVIEW_HASH =~ ^[0-9a-f]{7,40}$ ]] || exit 1
readonly REVIEW_HASH
git fetch origin main || exit 1
review=$(git rev-parse --verify "$REVIEW_HASH^{commit}") || exit 1
test "$(git rev-parse FETCH_HEAD)" = "$review" || exit 1
work="$HOME/run-${review:0:7}"
if [ ! -d "$work" ]; then
  git worktree add --detach "$work" "$review" || exit 1
fi
cd "$work" || exit 1
test "$(git rev-parse HEAD)" = "$review" || exit 1
if git symbolic-ref -q HEAD; then exit 1; fi
state=$(git status --porcelain) || exit 1
test -z "$state" || exit 1
source ~/venvs/ops/bin/activate || exit 1
export PIP_USER=0 CUDA_VISIBLE_DEVICES=0
unset FORCE
```

If the worktree already exists, the same HEAD, detached-state and status checks apply. The queue requires the reviewed commit to match fetched main. If main advanced, stop and request a newly reviewed launch commit. Use only the dedicated worktree for this run.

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
dry_out=$HOME/sweeps/dry-${review:0:7}-$(date +%Y%m%d)
test ! -e "$dry_out" && gpu_idle && \
  DRY_RUN=1 OUT="$dry_out" python -m b200.night_queue
cat "$dry_out/STATUS.md"
```

Inspect the dry run's job statuses, controls, and logs. Start the real queue only when those checks satisfy the reviewed launch criteria.

```bash
python -m b200.night_queue --plan
real_out=$HOME/sweeps/night-${review:0:7}-$(date +%Y%m%d)
test ! -e "$real_out" && gpu_idle && \
  DRY_RUN=0 OUT="$real_out" python -m b200.night_queue
cat "$real_out/STATUS.md"
```

## 6. Reattach or resume

```bash
tmux -L ops-queue attach-session -t ops
```

If the queue is still running, monitor the existing session. If it stopped, check the recorded `STATUS.md` and confirm the old queue is no longer running. Recreate the credential-cache session if it expired or the container restarted. Reuse the same detached checkout, exact OUT path, dry-run flag, device, and batch settings. The example resumes the real queue using the retained shell variable. If starting a new shell, repeat the setup in steps 2 through 4 without creating another worktree, and set `real_out` to the exact recorded path.

```bash
cd "$work" || exit 1
test "$(git rev-parse HEAD)" = "$review" || exit 1
state=$(git status --porcelain) || exit 1
test -z "$state" || exit 1
test -f "$real_out/queue_manifest.json" && gpu_idle && \
  DRY_RUN=0 OUT="$real_out" python -m b200.night_queue
```

After publication has finished, clear the in-memory cache and its overrides.

```bash
git credential-cache exit
unset GIT_CONFIG_COUNT GIT_CONFIG_KEY_0 GIT_CONFIG_VALUE_0
unset GIT_CONFIG_KEY_1 GIT_CONFIG_VALUE_1
```
