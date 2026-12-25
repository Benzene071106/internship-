import asyncio
from argparse import Namespace
import json
from pathlib import Path
import sys

import pytest

from stress import gateway_worst
from stress.gateway_worst import BUDGET, NARROW, OUTPUT, PROMPT, RATE, SHIELD, judge

PLAN = (Path(__file__).parents[1] / "docs/gateway_worst.md").read_text(encoding="utf-8")
DAY = 86_400


class Run:
    """300 seconds in which nothing went wrong. A test breaks one thing."""

    def __init__(self):
        self.rows, self.log = [], {}
        self.rest = dict(seconds=300, left_over=[], after_crash=429, today=0, broken=[], leaked=[], gateway_alive=True)
        for second in range(300):
            self.add("steady", second)
            for kind, status in (("stranger", 401), ("other tenant", 403), ("shield", 400)):
                self.add(kind, second, status)
        for second in range(0, 60, 2):
            self.add("narrow", second)
            self.add("narrow", second)
            self.add("rate", second)
            self.add("spender", second, 200 if second < 42 else 429)

    def add(self, kind, start, status=200, **changes):
        trace, ok = str(len(self.rows)), status == 200
        self.rows.append({"kind": kind, "start": start, "status": status, "trace": trace, "prompt": PROMPT, "seen": OUTPUT * ok, "whole": ok,
                          "hung": False, "sequences": 1, **changes})
        self.log[trace] = {"group": kind, "ts_start": start, "e2e_s": 1.5, "prompt_tokens": PROMPT * ok, "output_tokens": OUTPUT * ok}

    def failed(self):
        result = judge(self.rows, self.log, **self.rest)
        return result["verdict"], [row["check"] for row in result["checks"] if not row["passed"]]


def test_a_clean_run_passes():
    assert Run().failed() == ("PASS", [])


@pytest.mark.parametrize("kind, status, words", [
    ("stranger", 200, "without a valid sign-in"), ("stranger", 502, "without a valid sign-in"), ("other tenant", 200, "another tenant"),
    ("shield", 502, "harmful"), ("steady", 401, "refused as invalid"), ("steady", 500, "never explains"), ("steady", None, "never explains"),
    ("steady", 429, "no limit to hit")])
def test_one_wrong_status_fails(kind, status, words):
    run = Run()
    run.add(kind, 10, status)
    verdict, failed = run.failed()
    assert verdict == "FAIL" and len(failed) == 1 and words in failed[0]


@pytest.mark.parametrize("whole, status, charge, passes", [
    (True, 200, OUTPUT, True), (True, 200, OUTPUT + 1, False), (True, 200, 0, False),
    (False, 200, 10, True), (False, 200, OUTPUT, True), (False, 200, 9, False), (False, 200, OUTPUT + 1, False),
    (False, 502, 0, True), (False, 502, 1, False)])
def test_charges(whole, status, charge, passes):
    run = Run()
    run.add("steady", 10, status, whole=whole, seen=OUTPUT if whole else 10)
    run.log[run.rows[-1]["trace"]]["output_tokens"] = charge
    assert run.failed() == (("PASS", []) if passes else ("FAIL", ["wrong charges"]))


def test_limits():
    run = Run()
    run.add("narrow", 10)
    run.rows += [dict(run.rows[-1], kind="rate", trace="0")] * (RATE + RATE * 301 // 60)
    run.add("spender", 50)
    run.add("spender", 51)
    assert run.failed() == ("FAIL", ["in-flight limit exceeded", "requests above the per-minute limit", "daily budget exceeded"])


def test_two_answers_of_one_request_count_twice():
    run = Run()
    run.add("narrow", 1000, sequences=NARROW)
    assert run.failed()[0] == "PASS"
    run.add("narrow", 1000, sequences=1)
    assert run.failed() == ("FAIL", ["in-flight limit exceeded"])


@pytest.mark.parametrize("change", [{"left_over": ["gateway_inflight 1"]}, {"after_crash": 200}, {"broken": ["row 3"]}, {"leaked": ["gateway.log"]},
                                    {"gateway_alive": False}])
def test_state_at_the_end(change):
    run = Run()
    run.rest.update(change)
    verdict, failed = run.failed()
    assert verdict == "FAIL" and len(failed) == 1


def test_a_budget_starts_again_at_midnight():
    run = Run()
    run.rest.update(today=1, after_crash=200)
    for _ in range(3):
        run.add("spender", DAY + 1)
    assert run.failed() == ("PASS", [])


def test_a_server_that_was_never_there_is_no_pass():
    run = Run()
    for row in run.rows:
        if row["status"] == 200:
            row.update(status=502, whole=False, seen=0)
            run.log[row["trace"]].update(prompt_tokens=None, output_tokens=None)
    run.rest["after_crash"] = 502
    assert run.failed() == ("INVALID", [])


def test_plan_states_the_numbers_that_are_used():
    for words in (f"budget of {BUDGET} tokens", f"only {NARROW} answers", f"{RATE} per minute are", f"{len(SHIELD)} kinds",
                  f"after {gateway_worst.TIMEOUT_S + gateway_worst.SLACK_S} seconds", f"fewer than {gateway_worst.MIN_SERVED} requests",
                  f"fewer than {gateway_worst.MIN_ATTACKS} attacks"):
        assert words in PLAN


@pytest.mark.skipif(sys.platform != "linux", reason="uses process groups, as on the GPU host")
@pytest.mark.parametrize("broken", [False, True])
def test_rehearsal_with_a_kill_and_a_restart(tmp_path, monkeypatch, broken):
    if broken:  # A Gateway that lets one bad request through and allows one answer too many.
        real = gateway_worst.gateway
        monkeypatch.setattr(gateway_worst, "gateway", lambda *args, **settings: real(
            *args, **{**settings, "group_limits": {"narrow": NARROW + 1}, "extra_request_fields": ["guided_regex"]}))
    code = asyncio.run(gateway_worst.main(Namespace(out=tmp_path, rehearse=True, seconds=45, model="m", vllm_log=None)))
    result = json.loads((tmp_path / "result.json").read_text())
    failed = [row["check"] for row in result["checks"] if not row["passed"]]
    assert result["verdict"] == "NOT JUDGED" and "502" in result["statuses"]["steady"]
    assert failed == (["harmful requests that did not get 400", "in-flight limit exceeded"] if broken else [])
    assert code == broken, result["reasons"]
