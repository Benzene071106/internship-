import subprocess

from scripts.demo import run


def test_demo_exits_nonzero_when_any_step_fails(tmp_path):
    called = []

    def broken(out):
        called.append("first")
        raise subprocess.CalledProcessError(1, ["test fixture"])

    def successful(out):
        called.append("second")
        return "artifact"

    assert run(tmp_path, (("Broken", broken), ("Independent", successful))) == 1
    assert called == ["first", "second"]
    summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert "FAIL | Broken" in summary and "OK | Independent" in summary
    assert run(tmp_path, (("Independent", successful),)) == 0
