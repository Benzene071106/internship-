"""Sample the assigned GPU once per interval, independently of scrapes."""
import os
import sys
import time

from prometheus_client import REGISTRY, start_http_server
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily


REASONS = ("gpu_idle", "applications_clocks_setting", "sw_power_cap", "hw_slowdown",
           "sync_boost", "sw_thermal_slowdown", "hw_thermal_slowdown",
           "hw_power_brake_slowdown", "display_clock_setting")
# NVIDIA's health checks rate these four as critical: https://docs.nvidia.com/health-validation/reference/checks/xid
# 48 uncorrectable memory error, 64 failed row remap, 79 GPU fell off the bus, 95 uncontained memory error.
CRITICAL_XIDS = {48, 64, 79, 95}
INFORMATIONAL_XIDS = {45}  # Cleanup of a stopped process. Normal on a shared GPU.


class Snapshot:
    def __init__(self, nvml, device):
        self.n = nvml
        self.device = device
        self.metrics = ()
        self.events = None
        self.xids, self.last_xid = {}, 0
        self.readable = True

    def collect(self):
        return iter(self.metrics)

    def watch_xids(self):
        """Count the driver's XID error events from now on. NVML does not report earlier ones."""
        n = self.n
        try:
            events = n.nvmlEventSetCreate()
            n.nvmlDeviceRegisterEvents(self.device, n.nvmlEventTypeXidCriticalError, events)
        except n.NVMLError as error:
            print(f"nvml_exporter: XID events unavailable ({type(error).__name__})", file=sys.stderr, flush=True)
            return
        self.events = events
        # Every kind starts at 0, so that the first error already counts as an increase.
        self.xids = {"critical": 0, "informational": 0, "other": 0}

    def xid_metrics(self):
        n = self.n
        while self.events is not None:
            try:
                xid = int(n.nvmlEventSetWait_v2(self.events, 0).eventData)
            except n.NVMLError_Timeout:
                break
            except n.NVMLError:  # The device is gone. Keep reporting what was counted.
                self.events = None
                break
            kind = "critical" if xid in CRITICAL_XIDS else "informational" if xid in INFORMATIONAL_XIDS else "other"
            self.xids[kind] += 1
            self.last_xid = xid
        if not self.xids:
            return []
        errors = CounterMetricFamily("nvml_xid_errors", "XID errors since the exporter started", labels=["kind"])
        for kind, count in self.xids.items():
            errors.add_metric([kind], count)
        return [errors, GaugeMetricFamily("nvml_last_xid", "Most recent XID code, or 0", value=self.last_xid)]

    def update(self):
        """Refresh without exiting. A lost GPU must stay visible as nvml_gpu_readable 0 with its last XID."""
        try:
            self.refresh()
            self.readable = True
        except self.n.NVMLError as error:
            if self.readable:  # Log the change, not every two-second sample.
                print(f"nvml_exporter: GPU not readable ({type(error).__name__})", file=sys.stderr, flush=True)
            self.readable = False
            self.metrics = (GaugeMetricFamily("nvml_gpu_readable", "1 while NVML can read the GPU", value=0),
                            GaugeMetricFamily("nvml_last_read_timestamp_seconds", "When the GPU was last read", value=time.time()),
                            *self.xid_metrics())

    def refresh(self):
        n, gpu = self.n, self.device
        metrics = [GaugeMetricFamily("nvml_gpu_readable", "1 while NVML can read the GPU", value=1), *self.xid_metrics()]
        specs = (
            ("sm_clock_mhz", n.nvmlDeviceGetClockInfo, (n.NVML_CLOCK_SM,), 1),
            ("memory_clock_mhz", n.nvmlDeviceGetClockInfo, (n.NVML_CLOCK_MEM,), 1),
            ("power_watts", n.nvmlDeviceGetPowerUsage, (), 0.001),
            ("temperature_celsius", n.nvmlDeviceGetTemperature, (n.NVML_TEMPERATURE_GPU,), 1),
        )
        for name, read, args, scale in specs:
            metrics.append(GaugeMetricFamily("nvml_" + name, name, value=read(gpu, *args) * scale))
        mem = n.nvmlDeviceGetMemoryInfo(gpu)
        for field in ("used", "total"):
            metrics.append(GaugeMetricFamily(f"nvml_memory_{field}_bytes", field, value=getattr(mem, field)))
        metrics.append(GaugeMetricFamily("nvml_gpu_utilization_percent", "GPU busy time",
                                         value=n.nvmlDeviceGetUtilizationRates(gpu).gpu))
        try:
            mask = n.nvmlDeviceGetCurrentClocksEventReasons(gpu)
        except (AttributeError, n.NVMLError_FunctionNotFound):
            mask = n.nvmlDeviceGetCurrentClocksThrottleReasons(gpu)
        reasons = GaugeMetricFamily("nvml_clocks_event_reason", "Active clock event", labels=["reason"])
        for bit, reason in enumerate(REASONS):
            reasons.add_metric([reason], int(bool(mask & (1 << bit))))
        metrics.append(reasons)
        ecc = CounterMetricFamily("nvml_ecc_errors", "Aggregate ECC errors", labels=["type"])
        for label, kind in (("corrected", n.NVML_MEMORY_ERROR_TYPE_CORRECTED),
                            ("uncorrected", n.NVML_MEMORY_ERROR_TYPE_UNCORRECTED)):
            try:
                count = n.nvmlDeviceGetTotalEccErrors(gpu, kind, n.NVML_AGGREGATE_ECC)
            except n.NVMLError_NotSupported:
                continue
            ecc.add_metric([label], count)
        metrics.append(ecc)
        # A call into a hung driver never returns, and collect() goes on serving the last numbers. This one shows it.
        metrics.append(GaugeMetricFamily("nvml_last_read_timestamp_seconds", "When the GPU was last read", value=time.time()))
        self.metrics = tuple(metrics)


def main():
    import pynvml as n

    n.nvmlInit()
    try:
        selector = os.environ.get("GPU_INDEX", "0")
        device = (n.nvmlDeviceGetHandleByIndex(int(selector)) if selector.isdecimal()
                  else n.nvmlDeviceGetHandleByUUID(selector))
        snapshot = Snapshot(n, device)
        snapshot.watch_xids()
        snapshot.refresh()  # Unlike update(), this fails at start-up if the GPU cannot be read.
        REGISTRY.register(snapshot)
        start_http_server(int(os.environ.get("NVML_EXPORTER_PORT", 9400)), addr="127.0.0.1")
        while True:
            time.sleep(2)
            snapshot.update()
    finally:
        n.nvmlShutdown()


if __name__ == "__main__":
    main()
