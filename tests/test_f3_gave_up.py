from functools import partial
import json

import pytest

from enginesim import Engine
from scripts.f3_gave_up_cases import record
from tests.test_f3_crowds import night
from twinloop import f3_crowds, f3_gave_up, f3_loop


def write(path, lines):
    path.write_text("".join(json.dumps(line) + "\n" for line in lines))
    return path


def line(group="A", at=0.0, **changes):
    return {"group": group, "ts_start": at, "probe": "0", "status": "ok", "http_code": 200, "prompt_tokens": 100, "output_tokens": 10,
            "ttft_s": 0.1, "e2e_s": 1.0, **changes}


GONE = {"status": "error", "http_code": None, "prompt_tokens": None, "output_tokens": None, "ttft_s": None, "e2e_s": 30.0}


def test_given_up_requests_get_their_wait_and_the_teams_usual_size(tmp_path):
    log = write(tmp_path / "log", [
        line(), line(at=1, prompt_tokens=300, output_tokens=30), line(at=2, prompt_tokens=200, output_tokens=20), line("B", 3, prompt_tokens=900),
        line(at=4, **GONE),                                                      # no first token
        line(at=5, **GONE | {"http_code": 200, "ttft_s": 12.0}),                 # gave up while reading
        line("C", 6, **GONE),                                                    # a team without a complete answer
        line(at=7, **GONE | {"e2e_s": 2.0}),                                     # gave up too early to tell
        line(at=8, **GONE | {"http_code": 502}), line(at=9, **GONE | {"http_code": 429}), line(at=10, **GONE | {"probe": "1"})])
    rows = f3_gave_up.read_log(log, 3.0)
    assert [(r.tenant, r.arrival, r.prompt, r.output, r.ttft, r.finish) for r in rows[4:]] == [
        ("A", 4, 200, 20, 30.0, 34.0), ("A", 5, 200, 20, 12.0, 35.0), ("C", 6, 250, 15, 30.0, 36.0)]
    assert rows[:4] == f3_loop.read_log(log)


def test_if_nobody_got_an_answer_no_team_is_blamed(tmp_path):
    rows = f3_gave_up.read_log(write(tmp_path / "log", [line(t, at, **GONE) for at in range(40) for t in "AB"]), 3.0)
    victims = f3_crowds.explain(rows, dict.fromkeys("AB", 3.0), Engine())["victims"]
    assert {t: v["answer"] for t, v in victims.items()} == {"A": "NON_LOAD", "B": "NON_LOAD"}


@pytest.mark.parametrize("read, answers", [(f3_loop.read_log, {"A": "OK", "B": "OK"}),
                                           (partial(f3_gave_up.read_log, target_s=3.0), {"A": "F", "B": "F"})])
def test_the_creeping_flood_with_impatient_teams(tmp_path, read, answers):
    """The usual reader finds only the first requests of the incident, before it got slow."""
    log = write(tmp_path / "log", [record(r, None if r.tenant == "F" else 30.0) for r in night(0)])
    victims = f3_crowds.explain(read(log), dict.fromkeys("ABF", 3.0), Engine(kv_tokens=443_536), 300.0)["victims"]
    assert {t: victims.get(t, {"answer": "OK"})["answer"] for t in "AB"} == answers
