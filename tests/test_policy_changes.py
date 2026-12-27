import os

import pytest
import yaml

from twinloop.audit import SQLiteAuditStore
from twinloop.policy_changes import Changes, read_settings, with_settings
from twinloop.policy_sim import Policy

GATEWAY = """\
# Production gateway. Keep this comment.
auth: required
upstream_url: http://127.0.0.1:8000
port: 8001
log_path: requests.jsonl
slos_path: slos.yaml
group_limits:  # who may run how much
  CSE: 64
tenants:
- {name: CSE, keys: [{sha256: %s, id: main}]}
buckets:
  ttft: [1.0, 3.0]
  itl: [0.05]
  e2e: [1.0]
""" % ("a" * 64)
SLOS = "window_s: 10\ntargets: {CSE: {ttft_p95_s: 3.0}}\n"
CAP = Policy("cap 16", {"CSE": 16}, (16384, {"AIML": 2}))
GOOD = {"verdict": "PASS (provisional)", "reason": "ok"}
RISKY = {"verdict": "RISKY", "reason": "misses the promise"}


@pytest.fixture
def config(tmp_path):
    (tmp_path / "slos.yaml").write_text(SLOS, encoding="utf-8")
    path = tmp_path / "gateway.yaml"
    path.write_text(GATEWAY, encoding="utf-8")
    path.chmod(0o640)
    return path


@pytest.fixture
def changes(tmp_path, config):
    return Changes(SQLiteAuditStore(tmp_path / "audit.sqlite"), "mechanism", config)


def test_a_change_goes_from_proposal_to_the_gateway_file_and_back(changes, config):
    number = changes.propose(CAP, GOOD, "asha")
    assert config.read_text(encoding="utf-8") == GATEWAY
    changes.approve(number, "ravi")
    changes.apply(number, "ravi")
    assert read_settings(config.read_text(encoding="utf-8")) == CAP.settings()
    changes.roll_back(number, "ravi", "tutor got slower")
    assert yaml.safe_load(config.read_text(encoding="utf-8")) == yaml.safe_load(GATEWAY)
    change, = changes.all()
    assert change["state"] == "ROLLED_BACK"
    assert [(step["action"], step["by"]) for step in change["steps"]] == [
        ("PROPOSED", "asha"), ("APPROVED", "ravi"), ("APPLIED", "ravi"), ("ROLLED_BACK", "ravi")]


def test_only_the_two_settings_are_touched(changes, config):
    number = changes.propose(CAP, GOOD, "asha")
    changes.approve(number, "ravi")
    changes.apply(number, "ravi")
    text = config.read_text(encoding="utf-8")
    before, after = yaml.safe_load(GATEWAY), yaml.safe_load(text)
    assert {k: v for k, v in after.items() if k not in ("group_limits", "fair_queue")} == {
        k: v for k, v in before.items() if k != "group_limits"}
    assert "Keep this comment." in text
    if os.name == "posix":
        assert config.stat().st_mode & 0o777 == 0o640


def test_nobody_approves_their_own_change(changes):
    number = changes.propose(CAP, GOOD, "asha")
    with pytest.raises(ValueError, match="someone else"):
        changes.approve(number, "asha")
    with pytest.raises(ValueError, match="someone else"):
        changes.approve(number, " Asha ")


def test_a_risky_change_needs_a_written_reason(changes):
    number = changes.propose(CAP, RISKY, "asha")
    with pytest.raises(ValueError, match="reason"):
        changes.approve(number, "ravi")
    changes.approve(number, "ravi", "exam week, agreed with CSE")
    assert changes.get(number)["steps"][-1]["reason"] == "exam week, agreed with CSE"


@pytest.mark.parametrize("path", [[], ["reject"], ["approve", "apply", "roll_back"], ["approve", "apply"]])
def test_only_an_approved_change_can_be_applied(changes, config, path):
    number = changes.propose(CAP, GOOD, "asha")
    for step in path:
        getattr(changes, step)(number, "ravi", "why")
    before = config.read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        changes.apply(number, "ravi")
    assert config.read_text(encoding="utf-8") == before


def test_a_change_approved_against_other_settings_is_not_applied(changes, config):
    number = changes.propose(CAP, GOOD, "asha")
    changes.approve(number, "ravi")
    config.write_text(GATEWAY.replace("CSE: 64", "CSE: 32"), encoding="utf-8")
    with pytest.raises(ValueError, match="changed since"):
        changes.apply(number, "ravi")
    assert "CSE: 32" in config.read_text(encoding="utf-8")


def test_rolling_back_keeps_a_key_that_was_revoked_meanwhile(changes, config):
    number = changes.propose(CAP, GOOD, "asha")
    changes.approve(number, "ravi")
    changes.apply(number, "ravi")
    config.write_text(config.read_text(encoding="utf-8").replace("a" * 64, "b" * 64), encoding="utf-8")
    changes.roll_back(number, "ravi", "slower")
    text = config.read_text(encoding="utf-8")
    assert "b" * 64 in text and "a" * 64 not in text
    assert read_settings(text)["group_limits"] == {"CSE": 64}


def test_a_hand_edit_after_applying_is_not_overwritten(changes, config):
    number = changes.propose(CAP, GOOD, "asha")
    changes.approve(number, "ravi")
    changes.apply(number, "ravi")
    config.write_text(config.read_text(encoding="utf-8").replace("16384", "8192"), encoding="utf-8")
    with pytest.raises(ValueError, match="changed since"):
        changes.roll_back(number, "ravi", "slower")


def test_a_policy_that_the_gateway_would_refuse_is_never_written(changes, config):
    number = changes.propose(CAP, GOOD, "asha")
    changes.approve(number, "ravi")
    broken = GATEWAY.replace("port: 8001", "timeout_s: -1")
    config.write_text(broken, encoding="utf-8")
    with pytest.raises(ValueError, match="timeout_s"):
        changes.apply(number, "ravi")
    assert config.read_text(encoding="utf-8") == broken
    assert sorted(p.name for p in config.parent.iterdir()) == ["audit.sqlite", "gateway.yaml", "slos.yaml"]


def test_a_crash_after_writing_the_file_can_be_finished(changes, config, monkeypatch):
    number = changes.propose(CAP, GOOD, "asha")
    changes.approve(number, "ravi")
    record = changes.store.record_event
    monkeypatch.setattr(changes.store, "record_event", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        changes.apply(number, "ravi")
    monkeypatch.setattr(changes.store, "record_event", record)
    changes.apply(number, "ravi")
    assert changes.get(number)["state"] == "APPLIED"


def test_no_change_no_proposal(changes):
    with pytest.raises(ValueError, match="nothing"):
        changes.propose(Policy("same", {"CSE": 64}), GOOD, "asha")


@pytest.mark.parametrize("name", ["", "  ", "a\nb", "x" * 200])
def test_a_name_is_needed(changes, name):
    with pytest.raises(ValueError, match="name"):
        changes.propose(CAP, GOOD, name)


def test_an_unknown_change_is_an_error(changes):
    with pytest.raises(ValueError, match="no change 7"):
        changes.approve(7, "ravi")


@pytest.mark.parametrize("text", [
    "group_limits: {CSE: 64}\nport: 1\n",
    "port: 1\ngroup_limits:\n  CSE: 64",
    "port: 1\n",
    "port: 1\nfair_queue: null\n# the end\n",
    "fair_queue:\n  max_pending_tokens: 5\n\n# about the port\nport: 1\n",
])
def test_settings_are_replaced_in_any_layout(text):
    new = with_settings(text, CAP.settings())
    assert read_settings(new) == CAP.settings()
    assert yaml.safe_load(new)["port"] == 1
    assert [line for line in text.splitlines() if line.startswith("#")] == [line for line in new.splitlines() if line.startswith("#")]
    assert read_settings(with_settings(new, {"group_limits": {}, "fair_queue": None})) == {"group_limits": {}, "fair_queue": None}
