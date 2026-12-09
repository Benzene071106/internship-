# C1 DGX runbook review

`docs/DGX_RUNBOOK.md` covers reviewed remote and commit, temporary Git credential caching, dedicated detached worktree, three idle samples, dry and real queue launches, resume, and cache cleanup. The queue commands are kept below 100 characters per line. G9 and G15 operational evidence only.

Local verification extracted all nine Bash blocks and ran Git Bash `bash -n`. A mocked GPU probe passed six cases, including memory and utilization boundaries and unavailable counters. No GPU, login, credential cache, or DGX command was exercised.
