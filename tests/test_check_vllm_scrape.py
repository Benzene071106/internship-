from io import BytesIO

import pytest

from scripts import check_vllm_scrape as check


def test_presence_and_panel_coverage_with_injected_query(tmp_path):
    (tmp_path / "alerts.yaml").write_text("expr: vllm:rule_only > 0\n")
    (tmp_path / "alerts_test.yml").write_text("series: vllm:fixture_only\n")
    dashboard = {"panels": [
        {"title": "queue", "targets": [{"expr": "vllm:num_waiting"}, {"expr": "vllm:num_running"}]},
        {"title": "cache", "targets": [{"expr": "clamp(predict_linear(vllm:kv_cache[5m], 600), 0, 1)"}]},
        {"title": "with fallback", "targets": [{"expr": "vllm:kv_cache or vector(0)"}]},
        {"title": "mixed", "targets": [{"expr": "vllm:kv_cache"}, {"expr": 'up{job="vllm:fake"}'}]},
    ]}
    calls = []

    def query(base, metric):
        calls.append((base, metric))
        return metric == "vllm:num_running"

    presence, empty = check.inspect("http://test.invalid", dashboard, tmp_path, query)
    assert presence == {"vllm:num_waiting": False, "vllm:num_running": True,
                        "vllm:kv_cache": False, "vllm:rule_only": False}
    assert empty == ["cache"]
    assert [metric for _, metric in calls] == sorted(presence)


def test_instant_vector_presence_and_errors(monkeypatch):
    responses = iter([
        b'{"status":"success","data":{"resultType":"vector","result":[{"value":[1,"0"]}]}}',
        b'{"status":"success","data":{"resultType":"vector","result":[]}}',
        b'{"status":"error","error":"bad query"}',
    ])

    def open_fake(url, timeout):
        assert url == "http://test.invalid/prom/api/v1/query?query=vllm%3Arequests"
        return BytesIO(next(responses))

    monkeypatch.setattr(check, "urlopen", open_fake)
    assert check.fetch("http://test.invalid/prom/", "vllm:requests")
    assert not check.fetch("http://test.invalid/prom/", "vllm:requests")
    with pytest.raises(ValueError, match="instant-vector"):
        check.fetch("http://test.invalid/prom/", "vllm:requests")
