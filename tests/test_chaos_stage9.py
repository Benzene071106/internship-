from pathlib import Path
from types import SimpleNamespace

import pytest

from eval.chaos import actions
from eval.chaos.__main__ import main
from eval.score_detection import load_truth


@pytest.mark.parametrize("command", [
    ["server-stop", "--record", "missing.json"],
    ["disk-fill", "--scratch", "/tmp/fixture", "--bytes", "1024", "--seconds", "2"],
    ["burst", "--data", "missing.csv", "--start-s", "0", "--end-s", "120",
     "--compression", "60", "--multiplier", "2", "--replay-out", "unused"],
])
def test_dry_run_never_invokes_actions(tmp_path, monkeypatch, capsys, command):
    for action in ("stop_server", "fill_scratch", "replay_burst"):
        monkeypatch.setattr(actions, action, lambda *a, **kw: pytest.fail("dry run performed a fault"))
    path = tmp_path / "truth.csv"
    assert main([*command, "--group", "A", "--incident-id", "fixture", "--truth-out", str(path)]) == 0
    assert "DRY RUN" in capsys.readouterr().out and not path.exists()


def test_confirmed_action_writes_scorer_ground_truth(tmp_path, monkeypatch):
    monkeypatch.setattr(actions, "fill_scratch", lambda *a: (100.0, 101.0))
    path = tmp_path / "truth.csv"
    assert main(["disk-fill", "--scratch", "/tmp/fixture", "--bytes", "1024", "--seconds", "1",
                 "--group", "A", "--incident-id", "d1", "--truth-out", str(path), "--i-am-sure"]) == 0
    [row] = load_truth(path, compression=1)
    assert (row.incident_id, row.kind, row.group, row.start, row.end) == ("d1", "disk-fill", "A", 100, 101)


@pytest.mark.parametrize("mismatch", [False, True])
def test_server_stop_uses_pidfd_and_checks_identity(tmp_path, monkeypatch, mismatch):
    record = actions.ProcessIdentity(123, 123, "original", "boot")
    closed, sent, acked = [], [], []
    monkeypatch.setattr(actions.os, "pidfd_open", lambda pid: 41, raising=False)
    monkeypatch.setattr(actions.os, "close", closed.append)
    monkeypatch.setattr(actions.signal, "pidfd_send_signal", lambda *args: sent.append(args), raising=False)
    identity = actions.ProcessIdentity(123, 123, "reused" if mismatch else "original", "boot")
    monkeypatch.setattr(actions, "process_identity", lambda pid: identity)
    kwargs = dict(acknowledge=lambda: acked.append(True), clock=iter((100, 102)).__next__)
    if mismatch:
        with pytest.raises(ValueError, match="identity"):
            actions.stop_server(record, **kwargs)
        assert not sent and not acked
    else:
        assert actions.stop_server(record, **kwargs) == (100, 102)
        assert sent == [(41, actions.signal.SIGTERM)] and acked == [True]
    assert closed == [41]


def test_disk_allocation_is_capped_and_own_scratch_is_cleaned(tmp_path, monkeypatch):
    monkeypatch.setattr(actions, "local_scratch", lambda path: tmp_path)
    monkeypatch.setattr(actions.shutil, "disk_usage", lambda path: SimpleNamespace(free=3_000_000_000))
    events = []
    monkeypatch.setattr(actions.os, "posix_fallocate", lambda fd, offset, count: events.append(count), raising=False)
    with pytest.raises(ValueError, match="size"):
        actions.fill_scratch(tmp_path, actions.MAX_SCRATCH_BYTES + 1, 2)
    def wait(seconds):
        assert seconds == 2 and len(list(tmp_path.iterdir())) == 1
        raise RuntimeError("interrupted")
    with pytest.raises(RuntimeError, match="interrupted"):
        actions.fill_scratch(tmp_path, 1024, 2, wait=wait)
    assert events == [1024] and list(tmp_path.iterdir()) == []


def test_burst_uses_fit_only_one_group_and_multiplies_arrival_rate(tmp_path, monkeypatch):
    from replay import driver, plan

    out = tmp_path / "replay"
    wanted = SimpleNamespace(row=SimpleNamespace(group="A"))
    other = SimpleNamespace(row=SimpleNamespace(group="B"))
    def select(path, config, part, start, end, compression):
        assert part == "fit" and (start, end, compression) == (0, 120, 120)
        return [wanted, other], 1
    async def run(arrivals, duration, gateway, output, **kwargs):
        assert arrivals == [wanted] and duration == 1 and output == out
        assert gateway == "http://127.0.0.1:8001" and kwargs["part"] == "fit"
        out.mkdir()
        (out / "events.jsonl").write_text('{"ts": 200, "type": "replay_start"}\n', encoding="utf-8")
        return {"valid": True}
    monkeypatch.setattr(plan, "select", select)
    monkeypatch.setattr(driver, "run_replay", run)
    assert actions.replay_burst(Path("fixture"), 0, 120, 60, 2, "A", out) == (200, 201)
