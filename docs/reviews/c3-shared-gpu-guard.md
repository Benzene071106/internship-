# C3 shared-GPU guard review

- `OPS_GIT_REMOTE` defaults to origin. Queue preflight checks both fetch and push URLs and prints the verified upstream. Publication repeats the upstream check before pushing from the results worktree. Unexpected URLs are withheld from output.
- Queue preflight records selected GPU identity, memory and utilization in the manifest before the launch. Utilization above 5% blocks launch unless FORCE=1. Missing or invalid telemetry blocks launch. The runbook's three-sample check and the measurement-time neighbour evidence still apply.
- Files: `b200/git_remote.py`, `b200/night_queue.py`, `b200/publish_results.py`, `b200/publish_results.sh`, `tests/test_night_queue.py`, `tests/test_publish_results.py`.
- Local Windows full suite: `143 passed, 1 skipped in 16.75s`. Repeated preflight tests and publisher tests: `221 passed in 15.28s`. Bash syntax check passed. No live publication or GPU run.
- This branch leaves the freeze and c999da3 queue-ready checkout intact. Adoption requires Harshit approval, a new reviewed commit and a fresh preflight. A manifest from before this change may have different resume settings. Do not change the checkout under an active run.
