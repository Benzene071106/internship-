# GPUHardwareError, GPUUnreadable and GPUDriverError

**Meaning**

| Alert | Cause | Urgency |
|---|---|---|
| `GPUHardwareError` | XID 48, 64, 79 or 95, or a new uncorrectable memory error. NVIDIA's [health checks](https://docs.nvidia.com/health-validation/reference/checks/xid) rate these codes as critical. | Page |
| `GPUUnreadable` | The exporter runs but NVML cannot read the GPU | Page |
| `GPUDriverError` | Any other XID except 45. Often one application's fault. | Ticket |

1. Read the code from `nvml_last_xid` and look it up in NVIDIA's [XID catalog](https://docs.nvidia.com/deploy/xid-errors/latest/analyzing-xid-catalog.html). The catalog gives the action for your GPU family. Follow it over this page.
2. For a page: stop sending new requests to this GPU. With several replicas, take its URL out of `upstream_urls`. In-flight requests may already be lost.
3. Do not trust results from a measured run that overlaps the error. Mark that run invalid.
4. Save `nvidia-smi -q` and the kernel log lines with `NVRM: Xid` before anyone resets anything.
5. A GPU reset or reboot needs the host's administrator. On a shared host, warn the other users first.
6. If the same GPU reports a critical code again after a reset, ask the administrator to contact the hardware vendor.

The exporter counts only errors that happen while it runs. After a restart, check the kernel log for earlier ones. If the driver does not allow XID events, the exporter says so once at start-up and exports no `nvml_xid_*` series, so these alerts then rely on ECC counts alone.
