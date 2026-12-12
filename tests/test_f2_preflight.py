import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from twinloop.audit import SQLiteAuditStore
from twinloop.f2_preflight import Prediction, evaluate
from twinloop.mechanism import Mechanism


@pytest.fixture
def setup(tmp_path):
    serving = {"model": "fixture", "gpu_name": "fixture", "vllm_version": "fixture", "flags": {},
               "max_num_batched_tokens": 8192, "max_model_len": 4096, "gpu_memory_utilization": 0.85}
    change = {"shape": [256, 64], "concurrency": 64, "group": "ChatGPT-API log", "serving": serving}
    lock = tmp_path / "lock.json"
    lock.write_text('{"fixed_parameters": {"batch_token_limit": 8192}}', encoding="utf-8")
    gate = tmp_path / "gate.json"
    gate.write_text('{"gate_state":"PASS"}', encoding="utf-8")
    store = SQLiteAuditStore(tmp_path / "audit.db")
    return SimpleNamespace(change=change, options={"mechanism": Mechanism.from_config(serving),
        "slo_path": Path("configs/slos.yaml"), "gate_path": gate, "lock_path": lock, "audit": store})


@pytest.mark.parametrize(("prediction", "gate", "verdict"), [
    (Prediction(True, 0.5, 1, 2, 320), "PASS", "PASS"),
    (Prediction(True, 0.5, 1, 4, 320), "PASS", "RISKY"),
    (Prediction(False, 1.01), "PASS", "RISKY"),
    (Prediction(False), "PASS", "UNKNOWN"),
    (Prediction(True, 0.5, 1, 2), "PASS", "UNKNOWN"),
    (Prediction(True, 0.5, 1, 2, 320), "CANDIDATE", "UNKNOWN"),
    (Prediction(True, 0.5, 1, 2, 320), "FAIL", "BLOCK"),
])
def test_gates_and_audits_with_a_fixture_predictor(setup, prediction, gate, verdict):
    setup.options["gate_path"].write_text(json.dumps({"gate_state": gate}), encoding="utf-8")
    def predict(shape, concurrency):
        assert shape == (256, 64) and concurrency == 64
        return prediction

    result = evaluate(setup.change, **setup.options, model_loader=lambda lock: predict)
    assert result["verdict"] == verdict
    record, = setup.options["audit"].query()
    assert record.payload == result


def test_missing_lock_and_lock_hash_changes_are_audited(setup):
    predict = lambda lock: lambda shape, concurrency: Prediction(True, 0.5, 1, 2, 320)
    one = evaluate(setup.change, **setup.options, model_loader=predict)
    path = setup.options["lock_path"]
    path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    two = evaluate(setup.change, **setup.options, model_loader=predict)
    path.unlink()
    missing = evaluate(setup.change, **setup.options, model_loader=predict)
    assert one["f1_lock_sha256"] != two["f1_lock_sha256"]
    assert missing["verdict"] == "UNKNOWN" and missing["f1_lock_sha256"] is None
    assert [r.payload for r in setup.options["audit"].query()] == [one, two, missing]
