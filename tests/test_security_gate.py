from datetime import date, timedelta
import importlib.util
from pathlib import Path
import sys

import pytest

SPEC = importlib.util.spec_from_file_location("pip_audit_gate", Path(__file__).resolve().parents[1] / "security" / "pip_audit_gate.py")
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)
TODAY = date(2026, 12, 22)


def write(tmp_path, text):
    path = tmp_path / "allow.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_checked_in_allow_list_is_valid():
    ids = gate.allowed(today=TODAY)
    assert ids == ["CVE-2026-137940"]


def test_valid_entries_become_ignore_arguments(tmp_path):
    path = write(tmp_path, "allow:\n  - {id: PYSEC-1, reason: no fix yet, expires: 2027-01-31}\n"
                           "  - {id: GHSA-x, reason: not reachable, expires: 2026-12-22}\n")
    ids = gate.allowed(path, TODAY)
    assert ids == ["PYSEC-1", "GHSA-x"]
    assert gate.command(ids, ["-r", "requirements-ops.txt"]) == [
        sys.executable, "-m", "pip_audit", "--progress-spinner", "off", "--ignore-vuln", "PYSEC-1", "--ignore-vuln", "GHSA-x",
        "-r", "requirements-ops.txt"]


@pytest.mark.parametrize("entry", [
    "{id: PYSEC-1, reason: old, expires: 2026-12-21}",
    "{id: PYSEC-1, reason: far, expires: 2027-12-31}",
    "{id: PYSEC-1, reason: no date}",
    "{id: PYSEC-1, expires: 2027-01-31}",
    "{id: PYSEC-1, reason: text date, expires: soon}",
    "{id: PYSEC-1, reason: extra, expires: 2027-01-31, note: x}",
    "PYSEC-1",
])
def test_bad_or_expired_entries_are_rejected(tmp_path, entry):
    with pytest.raises(ValueError):
        gate.allowed(write(tmp_path, f"allow:\n  - {entry}\n"), TODAY)


def test_allow_must_be_a_list(tmp_path):
    with pytest.raises(ValueError):
        gate.allowed(write(tmp_path, "allow: {}\n"), TODAY)
    with pytest.raises(ValueError):
        gate.allowed(write(tmp_path, "something: else\n"), TODAY)
    assert gate.allowed(write(tmp_path, f"allow:\n  - {{id: A, reason: r, expires: {TODAY + timedelta(days=90)}}}\n"), TODAY) == ["A"]
