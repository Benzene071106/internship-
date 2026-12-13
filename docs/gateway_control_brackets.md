# Gateway control brackets

The queue runs A/A, delay10 and normal controls immediately before and
after gateway acceptance. Each bracket has one attempt. A/A must pass
with absolute TTFT p95 delta below 3 ms. The delay10 control must fail
with a delta from 7 to 13 ms. The normal control accepts PASS or
INCONCLUSIVE as before. The gateway keeps its original acceptance verdict
when both brackets pass. A missing or failed bracket returns INCONCLUSIVE
and names pre, post, or both. The report preserves the raw gateway verdict.

`nvidia-smi` samples utilization and used memory every two seconds over
each arm invocation, including its warm-up and drain. The arm GPU summary
and acceptance report retain the samples. A shift in arm median from the
discarded warm-up median of more than 20 utilization percentage points
or 1,024 MiB adds an external-load suspicion flag. The flag is diagnostic.
A missing sample leaves the flag unknown. Shared GPU telemetry cannot
identify the cause of a utilization change on its own.

| Plan | Before | After | Added post bracket |
|---|---:|---:|---:|
| Dry | 11m 51s | 19m 36s | 7m 45s |
| Full | 3h 54m 04s | 4h 25m 37s | 31m 33s |

Both plans exclude startup and drains. The post bracket has 15 arms,
matching the pre bracket. Laptop verification uses fixtures and runs
no GPU workload.
