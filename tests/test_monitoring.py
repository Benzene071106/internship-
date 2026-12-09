import json
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from prometheus_client import CollectorRegistry, generate_latest

from exporter.nvml_exporter import Snapshot
from monitoring.render_rules import render


ROOT = Path(__file__).resolve().parents[1]
SLOS = yaml.safe_load((ROOT / "configs/slos.yaml").read_text(encoding="utf-8"))


class FakeNVML:
    NVML_CLOCK_SM, NVML_CLOCK_MEM, NVML_TEMPERATURE_GPU = 0, 1, 2
    NVML_MEMORY_ERROR_TYPE_CORRECTED, NVML_MEMORY_ERROR_TYPE_UNCORRECTED, NVML_AGGREGATE_ECC = 0, 1, 2
    NVMLError_NotSupported = ValueError
    NVMLError_FunctionNotFound = AttributeError

    def nvmlDeviceGetClockInfo(self, device, kind):
        return (1500, 2000)[kind]

    def nvmlDeviceGetTemperature(self, device, kind):
        return 60

    def nvmlDeviceGetPowerUsage(self, device):
        return 125000

    def nvmlDeviceGetMemoryInfo(self, device):
        return SimpleNamespace(used=100, total=200)

    def nvmlDeviceGetUtilizationRates(self, device):
        return SimpleNamespace(gpu=83)

    def nvmlDeviceGetCurrentClocksThrottleReasons(self, device):
        return 4

    def nvmlDeviceGetTotalEccErrors(self, device, kind, mode):
        if kind == 1:
            raise self.NVMLError_NotSupported()
        return 7


def test_nvml_snapshot():
    snap = Snapshot(FakeNVML(), object())
    snap.refresh()
    registry = CollectorRegistry()
    registry.register(snap)
    metrics = generate_latest(registry).decode()
    for sample in ("sm_clock_mhz 1500", "memory_clock_mhz 2000", "power_watts 125",
                   "temperature_celsius 60", "gpu_utilization_percent 83", "memory_used_bytes 100",
                   "memory_total_bytes 200", 'ecc_errors_total{type="corrected"} 7',
                   'clocks_event_reason{reason="sw_power_cap"} 1',
                   'clocks_event_reason{reason="gpu_idle"} 0'):
        assert "nvml_" + sample in metrics
    assert metrics.count("nvml_clocks_event_reason{") == 9
    assert 'type="uncorrected"' not in metrics


@pytest.mark.parametrize(("compression", "windows", "warn"), [
    (1, [(3600, 300), (21600, 1800), (259200, 21600)], False),
    (60, [(60, 30), (360, 30), (4320, 360)], True),
    (10000, [(30, 30)] * 3, True),
])
def test_burn_rules(compression, windows, warn, capsys):
    rules = render(SLOS, compression)["groups"][0]["rules"]
    assert bool(capsys.readouterr().err) == warn
    [watchdog] = [rule for rule in rules if rule["alert"] == "Watchdog"]
    assert watchdog["expr"] == "vector(1)"
    burn_rules = [rule for rule in rules if rule["alert"] == "GatewayTTFTBurn"]
    assert len(rules) == len(burn_rules) + 1

    tiers = ("page", "ticket", "info")
    targets = SLOS["targets"]
    by_group_and_tier = {(rule["labels"]["group"], rule["labels"]["severity"]): rule["expr"]
                         for rule in burn_rules}
    assert len(burn_rules) == len(by_group_and_tier) == len(tiers) * len(targets)
    assert by_group_and_tier.keys() == {(group, tier) for group in targets for tier in tiers}
    for group, target in targets.items():
        for tier_index, tier in enumerate(tiers):
            expr = by_group_and_tier[group, tier]
            assert expr.count(f'probe="0",group={json.dumps(group)}') == 4
            assert expr.count(f'le="{float(target["ttft_p95_s"])}"') == 2
            assert "\nand\n" in expr
            assert expr.count("> " + ("0.720", "0.30", "0.05")[tier_index]) == 2
            long, short = windows[tier_index]
            assert re.findall(r"\[(\d+)s\]", expr) == [str(long)] * 2 + [str(short)] * 2


def test_checked_in_c60_rules_match_current_slos():
    sample = ROOT / "monitoring/rules/slo_burn.C60.yml"
    assert yaml.safe_load(sample.read_text(encoding="utf-8")) == render(SLOS, 60)


@pytest.mark.skipif(not shutil.which("promtool"), reason="promtool unavailable")
def test_promtool(tmp_path):
    rules = tmp_path / "rules.yml"
    rules.write_text(yaml.safe_dump(render(SLOS, 60)))
    subprocess.run(["promtool", "check", "rules", str(rules)], check=True)
