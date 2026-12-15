"""The F2 gate fails pull requests that propose RISKY or BLOCK serving changes."""
import json
from pathlib import Path

from scripts import f2_gate

ROOT = Path(__file__).resolve().parents[1]
SERVING = json.loads((ROOT / "configs" / "serving_b200.json").read_text(encoding="utf-8"))


def change(tmp_path, name, shape, concurrency, **serving):
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps({"shape": shape, "concurrency": concurrency, "group": "ChatGPT-API log",
                                "serving": {**SERVING, **serving}}), encoding="utf-8")
    return path


def run(tmp_path, *paths, strict=False):
    argv = [str(p) for p in paths] + ["--audit", str(tmp_path / "audit.sqlite")]
    return f2_gate.main(argv + (["--strict"] if strict else []))


def test_committed_changes_pass(tmp_path):
    assert run(tmp_path) == 0


def test_kv_wall_change_fails(tmp_path, capsys):
    assert run(tmp_path, change(tmp_path, "kv", [2048, 64], 256)) == 1
    out = capsys.readouterr().out
    assert "**RISKY**" in out and "KV capacity" in out and "FAILED" in out


def test_slo_breaking_change_fails(tmp_path, capsys):
    assert run(tmp_path, change(tmp_path, "slo", [2048, 512], 32)) == 1
    assert "exceeds the group SLO" in capsys.readouterr().out


def test_serving_mismatch_blocks(tmp_path, capsys):
    assert run(tmp_path, change(tmp_path, "batch", [256, 512], 16, max_num_batched_tokens=4096)) == 1
    out = capsys.readouterr().out
    assert "**BLOCK**" in out


def test_unknown_is_advisory_unless_strict(tmp_path):
    path = change(tmp_path, "outside", [384, 96], 64)
    assert run(tmp_path, path) == 0
    assert run(tmp_path, path, strict=True) == 1


def test_unreadable_file_fails(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert run(tmp_path, bad) == 1


def test_verdicts_are_audited(tmp_path):
    from twinloop.audit import SQLiteAuditStore

    run(tmp_path, change(tmp_path, "kv", [2048, 64], 256))
    records = [r.payload for r in SQLiteAuditStore(tmp_path / "audit.sqlite").query()]
    assert records and records[-1]["verdict"] == "RISKY"


def test_writes_github_step_summary(tmp_path, monkeypatch):
    target = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(target))
    run(tmp_path, change(tmp_path, "kv", [2048, 64], 256))
    assert "F2 preflight gate" in target.read_text(encoding="utf-8")
