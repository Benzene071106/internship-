import numpy as np

from forecast import core, evaluate, settled, simulated, trouble, v5


def world(kv):
    t = 5.0 * np.arange(1, len(kv) + 1)
    nothing = np.full(len(kv), np.nan)
    return simulated.World(core.Series(t, np.array(kv), nothing, nothing, nothing, nothing), np.array([1.0]), np.array([0.1]))


def test_a_warning_near_the_end_is_open_not_false():
    rise = [0.3] + [0.3 + 0.05 * i for i in range(1, 11)]
    assert settled.split(world(rise), v5.OnTime)["open"]
    assert settled.split(world(rise + [0.5, 0.3] + [0.3, 0.31] * 15), v5.OnTime)["false"]
    assert settled.split(world(rise + [0.9, 1.0]), v5.OnTime)["right"]


def test_the_dgx_warning_after_the_stall_is_open():
    lines = (evaluate.ROOT / "docs/evidence/f4_trouble_readings.txt").read_text(encoding="utf-8").splitlines()
    (kv,) = [[float(value) for value in line.split()[2:]] for line in lines if line.startswith("11 kv")]
    assert {key: len(found) for key, found in settled.split(world(kv), v5.OnTime).items()} == {"right": 0, "false": 0, "open": 1}


def test_a_longer_recording_settles_it():
    assert settled.split(settled.go_on(0, evaluate.engine(1, 1)), v5.OnTime)["right"]
    assert not settled.split(trouble.predict(settled.BUSY_STALL), v5.OnTime)["right"]
