import hashlib

import pytest

from twinloop.mechanism import Mechanism, MechanismMismatch, guard


@pytest.fixture
def config():
    return dict(gpu_name="B200", model="synthetic-model", vllm_version="0.11.1",
                flags={"seed": 7, "enable_prefix_caching": False}, max_num_batched_tokens=8192,
                max_model_len=4096, gpu_memory_utilization=0.85)


def test_mechanism_canonical_identity_and_guard(config):
    model = Mechanism.from_config(config)
    reordered = dict(reversed(list(config.items())))
    reordered["flags"] = dict(reversed(list(config["flags"].items())))
    assert model.mechanism_id == Mechanism.from_config(reordered).mechanism_id
    assert model.mechanism_id == hashlib.sha256(model.canonical_config.encode("utf-8")).hexdigest()
    guard(reordered, model)
    config["flags"]["seed"] = 8
    with pytest.raises(MechanismMismatch, match="flags.seed"):
        guard(config, model)


@pytest.mark.parametrize(("key", "value"), [
    ("gpu_name", "H100"), ("model", "other"), ("vllm_version", "other"),
    ("flags", {"seed": 7, "enable_prefix_caching": True}),
    ("max_num_batched_tokens", 2048), ("max_model_len", 8192), ("gpu_memory_utilization", 0.9),
])
def test_each_mechanism_field_changes_identity(config, key, value):
    model = Mechanism.from_config(config)
    changed = dict(config, **{key: value})
    assert Mechanism.from_config(changed).mechanism_id != model.mechanism_id
    with pytest.raises(MechanismMismatch, match=key):
        guard(changed, model)


def test_guard_names_removed_and_added_flags(config):
    model = Mechanism.from_config(config)
    with pytest.raises(MechanismMismatch) as error:
        guard(dict(config, flags={"seed": 7, "chunk_size": 256}), model)
    assert error.value.keys == ("flags.chunk_size", "flags.enable_prefix_caching")
