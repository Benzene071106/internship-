"""The soak is only worth something if it notices books that are wrong."""
import json
import subprocess
import sys

import pytest

from stress.platform_test import ROOT, TENANT, TOKENS, Books


def row(trace, **changes):
    return json.dumps({"trace_id": trace, "group": TENANT, "ts_start": 100.0, "status": "ok", "prompt_tokens": 1, "output_tokens": TOKENS, **changes})


def test_the_books_of_the_soak_notice_every_kind_of_error(tmp_path):
    logs = [tmp_path / "0", tmp_path / "1"]
    books = Books(logs)
    for trace in ("good", "twice", "short", "missing", "killed", "refused"):
        books.saw(trace, 1 if trace == "killed" else 2, 50.0, "429" if trace == "refused" else "ok")
    books.saw("nowhere", 2, 50.0, "not_connected")
    books.kills.append((1, 60.0))
    logs[0].write_text("\n".join([row("good"), row("twice"), row("twice"), row("short", output_tokens=3)]) + "\n" + '{"torn', encoding="utf-8")
    logs[1].write_text(row("refused") + "\n", encoding="utf-8")
    books.compare(final=True)
    assert books.wrong == {"row_twice_or_unknown": 1, "row_differs": 2, "no_row": 1} and books.lost == 1
    assert sum(books.tokens.values()) == 4 * (TOKENS + 1) + 4


def test_a_row_that_is_faster_than_its_client_is_no_error(tmp_path):
    logs = [tmp_path / "0", tmp_path / "1"]
    logs[0].write_text(row("fast") + "\n", encoding="utf-8")
    logs[1].write_text("", encoding="utf-8")
    books = Books(logs)
    books.compare()
    books.saw("fast", 1, 50.0, "ok")
    books.compare(final=True)
    assert not books.wrong and not books.lost


def test_the_gateway_raises_the_limit_of_open_files():
    resource = pytest.importorskip("resource")
    code = ("import resource; from gateway.__main__ import allow_many_files; "
            "resource.setrlimit(resource.RLIMIT_NOFILE, (256, resource.getrlimit(resource.RLIMIT_NOFILE)[1])); "
            "allow_many_files(); print(*resource.getrlimit(resource.RLIMIT_NOFILE))")
    soft, hard = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    assert soft == hard == str(resource.getrlimit(resource.RLIMIT_NOFILE)[1])
