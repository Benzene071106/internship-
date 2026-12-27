# HostCPUSaturated

**Meaning:** the host's CPUs have been over 90% busy for 15 minutes. vLLM needs CPU to schedule and to turn tokens into text, so users can see slower tokens while the GPU looks idle.

1. Top consumers: `ps -eo pid,user,pcpu,etime,args --sort=-pcpu | head`.
2. Ours, but not serving, such as an analysis: stop it by PID, or run it again later under `nice -n 19`.
3. Someone else's: ask the owner. Stop only processes that you started.
4. vLLM itself: check for very many short requests, and see [limit a tenant](LimitATenant.md).
5. Resolves when the 5-minute average falls below 90%.
