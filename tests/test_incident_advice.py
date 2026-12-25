"""What limit the twin proposes during an overload, on the measured B200 floods of 18 December 2026."""
import json
from time import time
from pathlib import Path
from zipfile import ZipFile

import pytest
import yaml

from tests.test_model_lifecycle import SERVING
from twinloop import commands
from twinloop.audit import SQLiteAuditStore
from twinloop.incident import advise, explain
from twinloop.mechanism import Mechanism
from twinloop.models import Models
from twinloop.policy_changes import Changes

ROOT = Path(__file__).resolve().parents[1]
RAW = sorted((ROOT / "docs/evidence/dgx_fairness_distinct/raw").glob("*.zip"))
TARGETS = {"AIML": 3.0}


def trials(path):
    """The bursts of one launch: three without a limit and three with CSE limited to 16, for each of three floods."""
    with ZipFile(path) as archive:
        for name in sorted(n for n in archive.namelist() if n.endswith("/gateway.jsonl")):
            rows = sorted(map(json.loads, archive.read(name).splitlines()), key=lambda r: r["ts_start"])
            bursts = [[rows[0]]]
            for before, row in zip(rows, rows[1:]):
                if row["ts_start"] - before["ts_start"] > 2.5:
                    bursts.append([])
                bursts[-1].append(row)
            yield from ((number >= 3, burst) for number, burst in enumerate(bursts))


@pytest.fixture
def models(tmp_path):
    return Models(SQLiteAuditStore(tmp_path / "audit.sqlite"), Mechanism.from_config(SERVING))


def test_measured_floods_get_a_limit_for_the_right_team_and_protected_runs_get_none(models):
    advised = 0
    for path in RAW:
        for capped, rows in trials(path):
            found = advise(models, SERVING, rows, {"group_limits": {"CSE": 16}} if capped else {}, TARGETS)
            assert found["heaviest"] == "CSE" and found["missed"] == ([] if capped else ["AIML"])
            if capped:
                assert found["chosen"] is None and "nothing to protect" in explain(found)
            elif found["chosen"]:
                advised += 1
                assert found["chosen"]["ttft_p95_s"]["AIML"][1] <= 3.0 and found["chosen"]["limit"] <= found["running"] / 2
                assert "MODELED" in explain(found)
            else:
                assert "no limit on CSE surely helps" in explain(found)
    assert advised == 22  # of 27. In the other five the twin is not sure, and says so.


def flood():
    return next(trials(RAW[0]))[1]


def test_no_advice_without_somebody_to_protect(models):
    rows = flood()
    with pytest.raises(ValueError, match="fewer than two teams"):
        advise(models, SERVING, [r for r in rows if r["group"] == "CSE"], {}, TARGETS)
    with pytest.raises(ValueError, match="no requests"):
        advise(models, SERVING, [], {}, TARGETS)
    with pytest.raises(ValueError, match="longer or shorter"):
        advise(models, SERVING, [{**r, "prompt_tokens": 9000} for r in rows], {}, TARGETS)
    assert advise(models, SERVING, rows, {}, {})["chosen"] is None  # Nobody has a target.


def test_the_command_proposes_a_change_that_another_person_must_approve(tmp_path, monkeypatch, capsys):
    (tmp_path / "log.jsonl").write_text("\n".join(map(json.dumps, flood())), encoding="utf-8")
    (tmp_path / "slos.yaml").write_text(yaml.safe_dump({"targets": {"AIML": {"ttft_p95_s": 3.0}}}), encoding="utf-8")
    gateway = tmp_path / "gateway.yaml"
    gateway.write_text((ROOT / "configs/gateway.yaml").read_text(encoding="utf-8").replace("slos.yaml", (ROOT / "configs/slos.yaml").as_posix()), encoding="utf-8")
    asked = []
    monkeypatch.setattr(commands, "ask", lambda args, body: asked.append((args.incident, body)))
    (tmp_path / "key").write_text("k", encoding="utf-8")
    history = ["--audit", str(tmp_path / "audit.sqlite")]
    command = [*history, "advise", str(tmp_path / "log.jsonl"), "--gateway", str(gateway), "--slos", str(tmp_path / "slos.yaml"),
               "--by", "asha", "--incident", "abc", "--key-file", str(tmp_path / "key")]
    assert commands.main(command) == 1 and not asked and "newest row is" in capsys.readouterr().err  # An old log is no basis.
    late = time() - max(row["ts_start"] + (row["e2e_s"] or 0) for row in flood())
    (tmp_path / "log.jsonl").write_text("\n".join(json.dumps({**row, "ts_start": row["ts_start"] + late}) for row in flood()), encoding="utf-8")
    assert commands.main(command) == 0
    (incident, body), = asked
    assert incident == "abc" and body["name"] == "limit-tenant" and body["params"] == {"change": "1"} and "MODELED" in body["note"]
    book = Changes(SQLiteAuditStore(tmp_path / "audit.sqlite"), Mechanism.from_config(SERVING).mechanism_id, gateway)
    with pytest.raises(ValueError, match="someone else"):
        book.approve(1, "asha", "because")
    with pytest.raises(ValueError, match="needs a reason"):
        book.approve(1, "ravi")  # A replay is never as good as the PASS of a checked region.
    book.approve(1, "ravi", "approved on incident abc")
    book.apply(1, "ravi")
    assert "CSE" in yaml.safe_load(gateway.read_text(encoding="utf-8"))["group_limits"]
