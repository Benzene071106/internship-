import pytest

from twin import f1_validation


def test_published_sweep_loads_without_git(monkeypatch):
    monkeypatch.setenv("PATH", "")
    assert set(f1_validation.load_sweep()) == set(f1_validation.SHAPES)


def test_a_changed_copy_is_refused(tmp_path, monkeypatch):
    for path in f1_validation.SWEEP_DIR.glob("*.csv"):
        (tmp_path / path.name).write_bytes(path.read_bytes() + b"\n")
    monkeypatch.setattr(f1_validation, "SWEEP_DIR", tmp_path)
    with pytest.raises(ValueError, match="is not the copy published"):
        f1_validation.load_sweep()
