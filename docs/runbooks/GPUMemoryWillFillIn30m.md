# GPUMemoryWillFillIn30m

**Meaning:** GPU memory is over 85% used and its 15-minute trend passes the total within 30 minutes. vLLM takes its share when it starts and then stays level, so growth usually comes from another process.

1. Who uses it? `nvidia-smi --query-compute-apps=pid,used_memory,process_name --format=csv`, and `ps -o user,etime,args -p <pid>` for the owner.
2. If vLLM has just started, wait for it to finish loading. The alert resolves when the use is level.
3. If another user's job is growing, ask the owner. Stop only processes that you started.
4. If ours is growing, save its log and restart it. Requests in flight will fail.
5. When memory runs out, the process that asks for more fails, and that can be vLLM. Warn the tenants if you cannot stop the growth.
