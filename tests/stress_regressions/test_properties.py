"""Optional Hypothesis checks on an integrated CPU checkout."""
from math import fsum
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

pytest.importorskip("hypothesis")
from hypothesis import given, settings, strategies as st

from twin.f4_trend import build_trend_payload
from twinloop.f3_blame import attribute


@settings(max_examples=25, deadline=None)
@given(st.lists(st.integers(0, 100), min_size=3, max_size=3))
def test_shapley_efficiency_symmetry_and_null_player(gifts):
    weights = dict(zip("ABCD", [gifts[0], gifts[0], gifts[1] + gifts[2], 0]))
    result = attribute("ABCD", lambda subset, scale: (sum(weights[g] for g in subset) ** 2) * scale)
    shares = result["shares_s"]
    assert fsum(shares.values()) == pytest.approx(result["excess_s"])
    assert shares["A"] == pytest.approx(shares["B"])
    assert shares["D"] == 0


@settings(max_examples=20, deadline=None)
@given(st.booleans(), st.floats(min_value=0.1, max_value=3), st.sampled_from(["PASS", "CANDIDATE", "FAIL"]))
def test_f2_cannot_pass_unseen_shapes_kv_wall_or_unapproved_gate(in_region, ratio, state):
    f2 = pytest.importorskip("twinloop.f2_preflight")
    from twinloop.mechanism import Mechanism

    class Audit:
        def record_verdict(self, *_):
            return 1

    config = {"gpu_name":"fixture", "model":"fixture", "vllm_version":"fixture", "flags":{},
              "max_num_batched_tokens":8192, "max_model_len":4096, "gpu_memory_utilization":0.85}
    with TemporaryDirectory() as temp:
        lock, gate = Path(temp) / "lock", Path(temp) / "gate"
        lock.write_text('{"fixed_parameters":{"batch_token_limit":8192}}')
        gate.write_text(f'{{"gate_state":"{state}"}}')
        result = f2.evaluate({"shape":[256,64], "concurrency":64, "group":"ChatGPT-API log", "serving":config},
                             mechanism=Mechanism.from_config(config), slo_path=Path("configs/slos.yaml"),
                             gate_path=gate, lock_path=lock, audit=Audit(),
                             model_loader=lambda _: lambda *args: f2.Prediction(in_region, ratio, 1, 2, 20))
    if not in_region or ratio > 1 or state != "PASS":
        assert result["verdict"] != "PASS"


@settings(max_examples=12, deadline=None)
@given(st.lists(st.floats(min_value=0, max_value=10, allow_nan=False), min_size=0, max_size=6))
def test_signal_trend_has_no_look_ahead(values):
    signal_api = pytest.importorskip("live.signals")
    replay_api = pytest.importorskip("live.replay_stream")
    group = "ChatGPT-API log"
    start = {"type":"replay_start","ts":100,"details":{"part":"fit","compression":60}}
    rows = [{"trace_id":f"fit-{i}", "group":group, "sent_s":10*i+1, "e2e_s":1} for i in range(len(values))]
    gateway = [{"trace_id":f"fit-{i}","group":group,"ts_start":101+10*i,"e2e_s":1,"status":"ok",
                "ttft_s":v,"itl_mean_s":0.02} for i,v in enumerate(values)]
    slos = {"window_s":10,"targets":{group:{"ttft_p95_s":3,"itl_p95_s":0.05}}}
    initial = [{"type":"replay_stop","ts":120}]
    later = [{"type":"replay_stop","ts":170}]
    a = signal_api.build_signals([start,*initial],rows,gateway,slos)
    b = signal_api.build_signals([start,*later],list(reversed(rows)),list(reversed(gateway)),slos)
    assert a == b[:2]
    assert len(list(replay_api.frames([start,*later],rows,gateway,b,[group]))) == 7
    if rows:
        for make in (lambda: signal_api.build_signals([start,*later],rows+rows,gateway,slos),
                     lambda: list(replay_api.frames([start,*later],rows+rows,gateway,b,[group]))):
            with pytest.raises(ValueError, match="duplicate"):
                make()
    no_data = signal_api.build_signals([start,*later],rows,[],slos)
    assert all(frame["trend"] is None for frame in no_data)
    assert build_trend_payload({})["trend"]["confidence"] == "INSUFFICIENT_DATA"
