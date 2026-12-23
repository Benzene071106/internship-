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


class FaultyNVML(FakeNVML):
    class NVMLError(Exception):
        pass

    class NVMLError_Timeout(NVMLError):
        pass

    class NVMLError_GpuIsLost(NVMLError):
        pass
    nvmlEventTypeXidCriticalError = 8

    def __init__(self, supported=True):
        self.pending, self.lost, self.supported = [], False, supported

    def nvmlEventSetCreate(self):
        return "events"

    def nvmlDeviceRegisterEvents(self, device, kinds, events):
        assert (kinds, events) == (8, "events")
        if not self.supported:
            raise self.NVMLError()

    def nvmlEventSetWait_v2(self, events, timeout):
        assert timeout == 0  # A wait here would delay the next sample.
        if self.pending:
            return SimpleNamespace(eventData=self.pending.pop(0))
        raise self.NVMLError_GpuIsLost() if self.lost else self.NVMLError_Timeout()

    def nvmlDeviceGetMemoryInfo(self, device):
        if self.lost:
            raise self.NVMLError_GpuIsLost()
        return super().nvmlDeviceGetMemoryInfo(device)


def nvml_values(snapshot):
    return {(sample.name, *sample.labels.values()): sample.value for family in snapshot.collect() for sample in family.samples}


def test_xid_errors_are_counted_by_kind_and_survive_a_lost_gpu(capsys):
    nvml = FaultyNVML()
    snapshot = Snapshot(nvml, object())
    snapshot.watch_xids()
    snapshot.update()
    values = nvml_values(snapshot)
    assert [values["nvml_xid_errors_total", kind] for kind in ("critical", "informational", "other")] == [0, 0, 0]
    assert values["nvml_last_xid",] == 0 and values["nvml_gpu_readable",] == 1

    nvml.pending = [13, 45, 45, 48]
    snapshot.update()
    values = nvml_values(snapshot)
    assert [values["nvml_xid_errors_total", kind] for kind in ("critical", "informational", "other")] == [1, 2, 1]
    assert values["nvml_last_xid",] == 48

    nvml.pending, nvml.lost = [79], True
    for _ in range(2):
        snapshot.update()
        values = nvml_values(snapshot)
        assert values["nvml_gpu_readable",] == 0 and values["nvml_last_xid",] == 79
        assert values["nvml_xid_errors_total", "critical"] == 2
        assert ("nvml_memory_used_bytes",) not in values  # No stale readings.
    assert capsys.readouterr().err.count("GPU not readable (NVMLError_GpuIsLost)") == 1


def test_exporter_works_where_xid_events_are_not_allowed(capsys):
    snapshot = Snapshot(FaultyNVML(supported=False), object())
    snapshot.watch_xids()
    snapshot.update()
    values = nvml_values(snapshot)
    assert values["nvml_gpu_readable",] == 1 and not any("xid" in name for name, *_ in values)
    assert "XID events unavailable" in capsys.readouterr().err


@pytest.mark.parametrize(("compression", "windows", "warn"), [
    (1, [(3600, 300), (21600, 1800), (259200, 21600)], False),
    (60, [(60, 30), (360, 30), (4320, 360)], True),
    (10000, [(30, 30)] * 3, True),
])
def test_burn_rules(compression, windows, warn, capsys):
    rendered = render(SLOS, compression)
    assert bool(capsys.readouterr().err) == warn
    if compression == 60:
        sample = ROOT / "monitoring/rules/slo_burn.C60.yml"
        assert yaml.safe_load(sample.read_text(encoding="utf-8")) == rendered
    rules = rendered["groups"][0]["rules"]
    [watchdog] = [rule for rule in rules if rule["alert"] == "Watchdog"]
    assert watchdog["expr"] == "vector(1)"
    burn_rules = [rule for rule in rules if rule["alert"] == "GatewayTTFTBurn"]
    slow_rules = [rule for rule in rules if rule["alert"].endswith("Slow")]
    assert len(rules) == len(burn_rules) + len(slow_rules) + 1
    expected = [(name, group, severity, metric, target[f"{metric}_p95_s"])
                for name, severity, metric in (("GatewayTTFTSlow", "page", "ttft"), ("GatewayITLSlow", "ticket", "itl"))
                for group, target in SLOS["targets"].items()]
    long, short = max(30, 600 // compression), max(30, 60 // compression)
    for rule, (name, group, severity, metric, limit) in zip(slow_rules, expected, strict=True):
        assert rule["alert"] == name and rule["labels"] == {"severity": severity, "group": group}
        assert rule["expr"].count(f'gateway_{metric}_seconds_bucket{{probe="0",group="{group}",le="{float(limit)}"}}') == 3
        assert rule["expr"].endswith(">= 10")
        assert re.findall(r"\[(\d+)s\]", rule["expr"]) == [str(long)] * 2 + [str(short)] * 2 + [str(long)] * 2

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


def test_error_budgets_cover_every_target_and_scale_with_the_replay():
    for compression, week in ((1, 604800), (60, 10080)):
        budgets = [rule for rule in render(SLOS, compression)["groups"][1]["rules"] if "record" in rule]
        assert {rule["record"] for rule in budgets} == {"gateway:error_budget_left:ratio"}
        assert [rule["labels"] for rule in budgets] == [
            {"slo": "availability"}, *({"slo": "ttft", "group": group} for group in SLOS["targets"])]
        assert {int(window) for rule in budgets for window in re.findall(r"\[(\d+)s\]", rule["expr"])} == {week}
        assert all('probe="0"' in selector for rule in budgets for selector in re.findall(r"\{(.*?)\}\[", rule["expr"]))


@pytest.mark.skipif(not shutil.which("promtool"), reason="promtool unavailable")
def test_promtool(tmp_path):
    rules = tmp_path / "rules.yml"
    rules.write_text(yaml.safe_dump(render(SLOS, 60)))
    subprocess.run(["promtool", "check", "rules", str(rules)], check=True)


def test_stack_script_can_append_the_watchdog_hook():
    """monitoring/stack.sh adds lines at the end of the file, so the last receiver must be the heartbeat."""
    text = (ROOT / "monitoring/alertmanager.yml").read_text(encoding="utf-8")
    config = yaml.safe_load(text + "    webhook_configs:\n      - url_file: /run/watchdog-url\n")
    assert config["receivers"][-1] == {"name": "heartbeat", "webhook_configs": [{"url_file": "/run/watchdog-url"}]}


def test_every_alert_has_a_runbook_and_is_in_the_catalogue():
    files = [yaml.safe_load((ROOT / "monitoring/rules" / name).read_text(encoding="utf-8")) for name in ("availability.yml", "predictive.yml")]
    rules = [rule for file in [*files, render(SLOS, 1)] for group in file["groups"] for rule in group["rules"] if "alert" in rule]
    listed = re.findall(r"^\| `(\w+)` \| ([a-z, ]+) \|", (ROOT / "docs/alerts.md").read_text(encoding="utf-8"), re.M)
    assert sorted(name for name, _ in listed) == sorted({rule["alert"] for rule in rules})
    for rule in rules:
        assert rule["labels"]["severity"] in dict(listed)[rule["alert"]], rule["alert"]
        page = rule["annotations"]["runbook_url"].split("/blob/main/")[1]
        assert (ROOT / page).is_file(), page


def test_every_runbook_is_about_the_alerts_that_link_to_it():
    from monitoring.dgx.cloud_rules import build
    files = [yaml.safe_load((ROOT / "monitoring/rules" / name).read_text(encoding="utf-8")) for name in ("availability.yml", "predictive.yml")]
    rules = [rule for file in [*files, render(SLOS, 1)] for group in file["groups"] for rule in group["rules"] if "alert" in rule]
    links = {(rule["alert"], rule["annotations"]["runbook_url"]) for rule in rules if rule["labels"].get("kind") != "change"}
    links |= {(rule["title"], rule["annotations"]["runbook_url"]) for rule in build("folder")}
    code = "".join(path.read_text(encoding="utf-8") for folder in ("gateway", "incidents", "exporter", "audit", "monitoring")
                   for path in (ROOT / folder).rglob("*.py"))
    for alert, url in links:
        page = url.split("/blob/main/")[1]
        assert page.startswith("docs/runbooks/"), f"{alert} links to {page}, which is not a runbook"
        text = (ROOT / page).read_text(encoding="utf-8")
        assert alert in text, f"{page} does not mention {alert}"
        assert re.search(r"^1\. ", text, re.M), f"{page} has no steps"
        if alert != "Watchdog":
            assert "**Meaning" in text, page
        # A metric named in a step must exist. Audit counters are built from the service's name.
        for metric in re.findall(r"\b(?:gateway|nvml|incident|synthetic)_\w+_total\b", text):
            assert metric in code or metric.replace("gateway_", "{service}_") in code, f"{page}: {metric}"


def test_runbooks_do_not_send_people_to_a_policy_the_gateway_ignores():
    for path in (ROOT / "docs/runbooks").glob("Gateway*.md"):
        assert "burst_cap" not in path.read_text(encoding="utf-8"), path.name



def test_the_real_stack_reads_every_service_that_the_demo_reads():
    """The demo's Prometheus read the notifier and the real one did not, so its two alerts could never fire."""
    real, demo = ({job["job_name"] for job in yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))["scrape_configs"]}
                  for path in ("monitoring/prometheus.yml", "monitoring/demo/prometheus.yml"))
    assert demo <= real


def test_nothing_that_serves_or_pages_imports_the_twin():
    for folder in ("gateway", "incidents", "monitoring", "exporter", "audit"):
        for path in (ROOT / folder).rglob("*.py"):
            assert not re.search(r"^\s*(?:from|import) (?:twin|twinloop|twinpipe|forecast|enginesim)\b",
                                 path.read_text(encoding="utf-8"), re.M), path


def test_the_architecture_page_names_alerts_that_exist():
    listed = set(re.findall(r"`(\w+)`", (ROOT / "docs/alerts.md").read_text(encoding="utf-8")))
    failures = (ROOT / "docs/architecture.md").read_text(encoding="utf-8").split("## What happens when a part dies")[1]
    named = set(re.findall(r"`([A-Z]\w+)`", failures))
    assert named and named <= listed
