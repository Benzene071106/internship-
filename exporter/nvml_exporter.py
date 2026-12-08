"""Sample the assigned GPU once per interval, independently of scrapes."""
import os
import time

from prometheus_client import REGISTRY, start_http_server
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily


REASONS = ("gpu_idle", "applications_clocks_setting", "sw_power_cap", "hw_slowdown",
           "sync_boost", "sw_thermal_slowdown", "hw_thermal_slowdown",
           "hw_power_brake_slowdown", "display_clock_setting")


class Snapshot:
    def __init__(self, nvml, device):
        self.n = nvml
        self.device = device
        self.metrics = ()

    def collect(self):
        return iter(self.metrics)

    def refresh(self):
        n, gpu = self.n, self.device
        metrics = []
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
        self.metrics = tuple(metrics)


def main():
    import pynvml as n

    n.nvmlInit()
    try:
        selector = os.environ.get("GPU_INDEX", "0")
        device = (n.nvmlDeviceGetHandleByIndex(int(selector)) if selector.isdecimal()
                  else n.nvmlDeviceGetHandleByUUID(selector))
        snapshot = Snapshot(n, device)
        snapshot.refresh()
        REGISTRY.register(snapshot)
        start_http_server(9400, addr="127.0.0.1")
        while True:
            time.sleep(2)
            snapshot.refresh()
    finally:
        n.nvmlShutdown()


if __name__ == "__main__":
    main()
