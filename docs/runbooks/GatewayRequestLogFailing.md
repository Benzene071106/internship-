# GatewayRequestLogFailing

**Meaning:** the Gateway could not write, or could not rotate, its request log. Users are still served. The missing rows are lost: usage and cost reports have a gap, and if the Gateway restarts, today's token budgets forget that usage.

1. Is the disk full? `df -h` on the volume that holds `log_path`. This is the usual cause. Free space, or grow the volume.
2. If not, check that the directory still exists and that the Gateway's user may write to it.
3. If only the rotation failed, a file for that day already exists or cannot be renamed. The Gateway keeps writing to the old file. Move the files by hand.
4. Do not restart the Gateway while a tenant is close to its daily budget, because the budget is read back from this log.
5. No restart is needed after the disk has space again. Note the start and the end of the gap for the cost report.
