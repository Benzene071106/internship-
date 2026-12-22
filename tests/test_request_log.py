import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import json
import os
from pathlib import Path

import aiohttp
from prometheus_client import CollectorRegistry
import pytest
import yaml

from gateway import cost
from gateway.app import create_app, load_config
from gateway.quota import Quotas, load_rows
from gateway.request_log import RequestLog
from stress.scorecard import ROOT, Replica
from test_gateway import serve

CONFIG = ROOT / "configs/gateway.yaml"


def at(day, hour=12):
    return datetime(2026, 12, day, hour, tzinfo=timezone.utc).timestamp()


def row(ts, group="g"):
    return {"group": group, "ts_start": ts, "prompt_tokens": 3, "output_tokens": 4, "e2e_s": 1.0, "http_code": 200}


def log(path, keep_days=None):
    return RequestLog(path, keep_days, CollectorRegistry())


def failures(book):
    return book.failures._value.get()


def test_one_file_for_each_day_and_old_ones_are_deleted(tmp_path):
    path = tmp_path / "requests.jsonl"
    for name in ("requests-2026-12-01.jsonl", "requests-2026-12-17.jsonl", "requests-notes.jsonl", "other-2026-12-01.jsonl"):
        (tmp_path / name).write_text("{}\n", encoding="utf-8")
    book = log(path, keep_days=3)
    book.open(at(20))
    book.write(row(at(20)), at(20))
    book.write(row(at(20, 23)), at(21, 0))
    book.write(row(at(21)), at(21))
    book.close()
    assert sorted(file.name for file in tmp_path.iterdir()) == [
        "other-2026-12-01.jsonl", "requests-2026-12-20.jsonl", "requests-notes.jsonl", "requests.jsonl"]
    assert len(load_rows(path)[0]) == 2 and failures(book) == 0


def test_a_gateway_that_was_off_at_midnight_rotates_when_it_starts(tmp_path):
    path = tmp_path / "requests.jsonl"
    path.write_text(json.dumps(row(at(20))) + "\n", encoding="utf-8")
    os.utime(path, (at(20), at(20)))
    book = log(path, keep_days=30)
    book.open(at(22))
    book.close()
    assert path.read_bytes() == b"" and len(load_rows(tmp_path / "requests-2026-12-20.jsonl")[0]) == 1


def test_without_keep_days_there_is_one_file(tmp_path):
    path = tmp_path / "requests.jsonl"
    path.write_text("{}\n", encoding="utf-8")
    os.utime(path, (at(1), at(1)))
    book = log(path)
    book.open(at(20))
    book.write(row(at(20)), at(20))
    book.write(row(at(25)), at(25))
    book.close()
    assert [file.name for file in tmp_path.iterdir()] == ["requests.jsonl"] and path.read_text(encoding="utf-8").count("\n") == 3


def test_a_file_that_exists_is_never_overwritten(tmp_path):
    path = tmp_path / "requests.jsonl"
    (tmp_path / "requests-2026-12-20.jsonl").write_text("keep\n", encoding="utf-8")
    book = log(path, keep_days=30)
    book.open(at(20))
    book.write(row(at(20)), at(20))
    book.write(row(at(21)), at(21))
    book.close()
    assert (tmp_path / "requests-2026-12-20.jsonl").read_text(encoding="utf-8") == "keep\n"
    assert len(load_rows(path)[0]) == 2 and failures(book) == 1


def test_a_torn_row_costs_one_row_and_not_two(tmp_path):
    class Full:
        closed = False

        def __init__(self, file):
            self.file, self.room = file, 10

        def write(self, data):
            if not self.room:
                raise OSError(28, "No space left on device")
            self.room -= (written := self.file.write(data[:self.room]))
            return written

        def close(self):
            self.file.close()
    path = tmp_path / "requests.jsonl"
    book = log(path)
    book.open(at(20))
    real, book.file = book.file, Full(book.file)
    book.write(row(at(20), "torn"), at(20))
    book.write(row(at(20), "lost"), at(20))
    book.file = real
    book.write(row(at(20), "after"), at(20))
    book.close()
    rows, bad = load_rows(path)
    assert [item["group"] for item in rows] == ["after"] and bad == [1] and failures(book) == 2


@pytest.mark.skipif(not Path("/dev/full").exists(), reason="needs /dev/full")
def test_a_full_disk_does_not_stop_inference(caplog):
    """Before this was fixed, every request failed while the metrics called it ok."""
    async def run():
        async with serve(Replica(1).app()) as backend:
            config = replace(load_config(CONFIG), upstream_url=backend, log_path=Path("/dev/full"))
            async with serve(create_app(config)) as url, aiohttp.ClientSession() as session:
                answers = []
                for stream in (True, False, True, False):
                    body = {"prompt": "x", "max_tokens": 1, "stream": stream}
                    async with session.post(url + "/v1/completions", json=body, headers={"X-Group": "g"}) as reply:
                        answers.append((reply.status, bool(await reply.read())))
                async with session.get(url + "/metrics") as reply:
                    return answers, await reply.text()
    answers, metrics = asyncio.run(run())
    assert answers == [(200, True)] * 4 and "gateway_request_log_failures_total 4.0" in metrics
    assert caplog.text.count("Request log write failed") == 1


def test_a_wrong_path_stops_the_start(tmp_path):
    (tmp_path / "file").write_text("", encoding="utf-8")
    with pytest.raises(OSError):
        log(tmp_path / "file" / "requests.jsonl").open(at(20))


def test_budgets_need_only_the_file_of_today(tmp_path):
    path = tmp_path / "requests.jsonl"
    book = log(path, keep_days=30)
    book.open(at(20))
    book.write(row(at(20)), at(20))
    book.write(row(at(21, 1)), at(21, 1))
    book.close()
    quotas = Quotas({"g": 100})
    quotas.restore(path, at(21, 2))
    assert quotas.used["g"] == 7


def test_cost_report_reads_several_days(tmp_path, capsys):
    for day in (20, 21):
        (tmp_path / f"requests-2026-12-{day}.jsonl").write_text(json.dumps(row(at(day))) + "\nbroken\n", encoding="utf-8")
    assert cost.main([*map(str, sorted(tmp_path.glob("*.jsonl"))), "--rate", "3600", "--currency", "INR", "--period", "week",
                      "--out", str(tmp_path / "out")]) == 0
    assert "skipped 2 unreadable" in capsys.readouterr().err
    text = (tmp_path / "out" / "cost.csv").read_text(encoding="utf-8")
    assert text.splitlines()[1].split(",")[1:3] == ["g", "1"] and len(text.splitlines()) == 3


@pytest.mark.parametrize("value", [0, -1, 1.5, "7", True])
def test_keep_days_must_be_a_positive_whole_number(tmp_path, value):
    data = yaml.safe_load(CONFIG.read_text(encoding="utf-8")) | {"log_keep_days": value, "slos_path": str(ROOT / "configs/slos.yaml"), "auth": "off"}
    (tmp_path / "gateway.yaml").write_text(yaml.safe_dump(data).replace("auth: 'off'", 'auth: "off"'), encoding="utf-8")
    with pytest.raises(ValueError, match="log_keep_days"):
        load_config(tmp_path / "gateway.yaml")
