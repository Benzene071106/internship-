"""Fingerprint the hardware and serving configuration used to fit a model."""
from dataclasses import dataclass
import hashlib
import json
from typing import Mapping


FIELDS = ("gpu_name", "model", "vllm_version", "flags", "max_num_batched_tokens",
          "max_model_len", "gpu_memory_utilization")


class MechanismMismatch(ValueError):
    def __init__(self, keys):
        self.keys = tuple(sorted(keys))
        super().__init__("Serving mechanism differs in: " + ", ".join(self.keys))


def canonical_json(config: Mapping) -> str:
    missing = [key for key in FIELDS if key not in config]
    if missing:
        raise ValueError("Missing mechanism fields: " + ", ".join(missing))
    if not isinstance(config["flags"], Mapping):
        raise ValueError("flags must map option names to their effective values")
    fields = {key: config[key] for key in FIELDS}
    fields["flags"] = dict(fields["flags"])
    return json.dumps(fields, sort_keys=True, separators=(",", ":"), allow_nan=False)


@dataclass(frozen=True)
class Mechanism:
    canonical_config: str

    @classmethod
    def from_config(cls, config: Mapping) -> "Mechanism":
        return cls(canonical_json(config))

    @property
    def mechanism_id(self) -> str:
        return hashlib.sha256(self.canonical_config.encode("utf-8")).hexdigest()


def guard(live_config: Mapping, mechanism: Mechanism) -> None:
    expected = json.loads(mechanism.canonical_config)
    missing = set(FIELDS) - live_config.keys()
    if missing:
        raise MechanismMismatch(missing)
    if not isinstance(live_config["flags"], Mapping):
        raise MechanismMismatch(["flags"])
    actual = json.loads(canonical_json(live_config))

    def differs(left, right):
        # JSON distinguishes a boolean from the corresponding integer.
        return json.dumps(left, sort_keys=True) != json.dumps(right, sort_keys=True)

    keys = {key for key in FIELDS if key != "flags" and differs(expected[key], actual[key])}
    expected_flags, actual_flags = expected["flags"], actual["flags"]
    keys.update(f"flags.{key}" for key in expected_flags.keys() | actual_flags.keys()
                if key not in expected_flags or key not in actual_flags
                or differs(expected_flags[key], actual_flags[key]))
    if keys:
        raise MechanismMismatch(keys)
