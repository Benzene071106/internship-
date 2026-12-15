# HostDiskWillFillIn4h

**Meaning:** a filesystem has under 25% free and its last hour's trend reaches zero within 4 hours.

1. Find the mount: `df -h <mountpoint>`; largest writers: `du -xh --max-depth=2 <mountpoint> | sort -h | tail`.
2. Common causes here: Prometheus TSDB growth (`~/obs/data`, `runs/`), sweep outputs, pip caches, model downloads.
3. Remove or move regenerable data first (caches, old `out/` runs); never delete `runs/` evidence without an archive.
4. If growth is a runaway process, stop that process by PID, then confirm the trend flattens in the dashboard.
5. Resolve when free space is above 25% or the 1-hour trend no longer reaches zero.
