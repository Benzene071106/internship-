import json

import pytest

from scripts import f3_cases, recheck_j6


@pytest.fixture
def runs(tmp_path, monkeypatch):
    monkeypatch.setattr(f3_cases, "load", lambda path: None)
    folders = []
    for name in ("dgx-f3-coalitions-20261225T055400Z-a", "dgx-f3-coalitions-20261225T072000Z-b"):
        folder = tmp_path / name
        (folder / "coalitions").mkdir(parents=True)
        for file, text in {"manifest.json": '{"status": "failed", "commit": "abc"}', "coalitions/f3_cases.jsonl": "", "coalitions.log": "fine",
                           "gpu-memory.txt": "172920\n173536\n173536\n", "gpu-memory-idle.txt": "15324\n15324\n"}.items():
            (folder / file).write_text(text)
        folders.append(folder)
    return folders


def test_the_first_run_is_accepted_once_and_keeps_its_old_manifest(runs):
    recheck_j6.recheck(runs[0])
    manifest = json.loads((runs[0] / "manifest.json").read_text())
    assert manifest["status"] == "completed" and manifest["commit"] == "abc" and "own server" in manifest["memory_rule"]
    assert json.loads((runs[0] / "manifest-rejected.json").read_text())["status"] == "failed"
    with pytest.raises(ValueError, match="not failed"):
        recheck_j6.recheck(runs[0])


def test_a_complete_repeat_goes_first(runs):
    (runs[1] / "manifest.json").write_text('{"status": "completed"}')
    with pytest.raises(ValueError, match="that one counts"):
        recheck_j6.recheck(runs[0])


@pytest.mark.parametrize(("which", "file", "text", "why"), [
    (1, "coalitions.log", "fine", "not the first run"),
    (0, "gpu-memory.txt", "172920\n180000\n", "someone else"),
    (0, "gpu-memory-idle.txt", "15324\n15940\n", "someone else"),
    (0, "coalitions.log", "Traceback (most recent call last)", "measurement itself"),
])
def test_nothing_else_is_accepted_and_nothing_changes(runs, which, file, text, why):
    (runs[which] / file).write_text(text)
    with pytest.raises(ValueError, match=why):
        recheck_j6.recheck(runs[which])
    assert json.loads((runs[which] / "manifest.json").read_text())["status"] == "failed"
