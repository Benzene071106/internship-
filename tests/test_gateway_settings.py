"""A misspelt setting stops the Gateway from starting, and every settings file and GPU test of this repository still starts it."""
import json
from pathlib import Path

import pytest
import yaml

from gateway.app import load_config
from stress import fair_queue_gpu, limits_gpu, worst_case

ROOT = Path(__file__).parents[1]
FILES = ("configs/gateway.yaml", "monitoring/deploy/gateway.yaml", "deploy/k8s/base/gateway.config.yaml", "deploy/k8s/kind/gateway.yaml")


def write(folder, policy=None, **changes):
    data = yaml.safe_load((ROOT / "configs/gateway.yaml").read_text(encoding="utf-8"))
    data.update({"slos_path": str(ROOT / "configs/slos.yaml"), **changes})
    if policy is not None:
        (folder / "policy.yaml").write_text(yaml.safe_dump(policy), encoding="utf-8")
        data["policy_path"] = "policy.yaml"
    (folder / "gateway.yaml").write_text(json.dumps(data), encoding="utf-8")
    return folder / "gateway.yaml"


@pytest.mark.parametrize("changes, message", [
    ({"group_limit": {"a": 1}}, "'group_limit' in the Gateway configuration: did you mean 'group_limits'"),
    ({"shared_limit": {"gateways": 2}}, "did you mean 'shared_limits'"),
    ({"zzz": 1}, r"'zzz' in the Gateway configuration$"),
    ({"policy": {"tokens_per_minutes": {"a": 1}}}, "in the policy file: did you mean 'tokens_per_minute'"),
    ({"policy": {"group_limits": {"a": 1}}}, "'group_limits' in the policy file"),
    ({"policy": []}, "must be a mapping"),
    ({"fair_queue": {"max_pending_token": 1}}, "fair_queue"),
    ({"late_warning": {"refused": True}}, "late_warning"),
])
def test_a_misspelt_setting_is_refused(tmp_path, changes, message):
    with pytest.raises(ValueError, match=message):
        load_config(write(tmp_path, **changes))


def test_a_misspelt_latency_is_refused(tmp_path):
    buckets = yaml.safe_load((ROOT / "configs/gateway.yaml").read_text(encoding="utf-8"))["buckets"]
    with pytest.raises(ValueError, match="'ttfts' in buckets: did you mean 'ttft'"):
        load_config(write(tmp_path, buckets={**buckets, "ttfts": [1]}))


@pytest.mark.parametrize("name", FILES)
def test_every_settings_file_is_accepted(tmp_path, name):
    data = yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))
    if data.pop("tenants_file", None):  # The keys are made at deployment.
        data["tenants"] = []
    data["slos_path"] = str(ROOT / "configs/slos.yaml")
    (tmp_path / "gateway.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    load_config(tmp_path / "gateway.yaml")


def test_the_settings_of_the_gpu_tests_are_accepted(tmp_path):
    for name, changes in {**limits_gpu.SETTINGS, "fair": {"fair_queue": {"max_pending_tokens": 16384}},
                          "worst case": worst_case.WorstLane.gateway_settings}.items():
        fair_queue_gpu.gateway(tmp_path, name, "http://127.0.0.1:1", auth="off", **changes)
        load_config(tmp_path / f"{name}.yaml")
