#!/usr/bin/env bash
# Runs one test from a fixed commit of a branch, in a folder of its own, so that nothing on main has to change for it.
#   bash scripts/at_commit.sh COMMIT COMMAND...
# What scripts/holiday.sh adds (--out, --resume, --base, --model, --pid, --vllm-log) goes on to the command.
set -euo pipefail

commit=${1:?a full commit hash}
shift
[[ $commit =~ ^[0-9a-f]{40}$ ]] || { echo "STOP: not a full commit hash: $commit"; exit 2; }
folder=$HOME/at-${commit:0:7}
cd "$(dirname "$0")/.."
if [[ ! -d $folder ]]; then
  git cat-file -e "$commit^{commit}" 2>/dev/null || git fetch -q origin "$commit"
  git worktree prune
  git worktree add -q --detach "$folder" "$commit"
fi
cd "$folder"
[[ $(git rev-parse HEAD) == "$commit" && -z $(git status --porcelain) ]] || { echo "STOP: $folder is not the clean commit $commit"; exit 2; }
export APPROVED_COMMIT=$commit  # b200/night_queue.py: main names this commit, so it needs no comparison with main.
exec "$@"
