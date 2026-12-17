import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from scripts import fairness


def test_upstream_requires_model(tmp_path, capsys):
    with pytest.raises(SystemExit) as error:
        fairness.main(["--out", str(tmp_path), "--upstream", "http://127.0.0.1"])
    assert error.value.code == 2
    assert "--upstream needs --model" in capsys.readouterr().err
    assert not (tmp_path / "results.md").exists()


@pytest.fixture
def small_workload(monkeypatch):
    arrivals = fairness.workload()
    selected = [next(item for item in arrivals if item.req.tenant == tenant)
                for tenant in ("AIML", "CSE")]
    monkeypatch.setattr(fairness, "workload", lambda *a, **k: selected)


def test_upstream_receives_model_and_report_uses_label(tmp_path, small_workload):
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append((self.path, request.get("model")))
            events = [
                {"choices": [{"index": 0, "text": "hello", "finish_reason": "length"}]},
                {"choices": [], "usage": {"prompt_tokens": 8, "completion_tokens": 4}},
            ]
            body = ("".join(f"data: {json.dumps(event)}\n\n" for event in events)
                    + "data: [DONE]\n\n").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            fairness.main(["--out", str(tmp_path), "--upstream",
                           f"http://127.0.0.1:{server.server_port}", "--model", "local-fixture",
                           "--label", "loopback stub"])
        finally:
            server.shutdown()
            thread.join()

    assert len(received) == 12
    assert set(received) == {("/v1/completions", "local-fixture")}
    report = (tmp_path / "results.md").read_text(encoding="utf-8")
    assert report.startswith("# Fairness results (loopback stub)\n")
    assert (tmp_path / "gateway.jsonl").is_file()


def test_default_mock_report_shape(tmp_path, small_workload):
    fairness.main(["--out", str(tmp_path)])
    report = (tmp_path / "results.md").read_text(encoding="utf-8")
    assert report.startswith("# Fairness results (mock backend, CPU)\n")
    expected_columns = ["Policy", "Repeat", "AIML p50 ms", "AIML p95 ms", "AIML p99 ms",
                        "AIML success rate", "CSE HTTP 429", "AIML served/offered",
                        "CSE served/offered"]
    table = [line.strip("|").split("|") for line in report.splitlines() if line.startswith("|")]
    assert [column.strip() for column in table[0]] == expected_columns
    assert len(table) == 10
    assert all(len(row) == len(expected_columns) for row in table)
    assert sum("median [min, max]" in row[1] for row in table) == 2
    assert "## Configurations" in report
    assert (tmp_path / "gateway.jsonl").is_file()


def test_flood_option_is_reported_and_validated(tmp_path, capsys):
    with pytest.raises(SystemExit) as error:
        fairness.main(["--out", str(tmp_path), "--flood", "0"])
    assert error.value.code == 2
    assert "--flood, --max-tokens and --prompt-words must be positive" in capsys.readouterr().err
    assert len(fairness.workload(100)) == 2 * (60 + 100)


def test_request_size_options_are_reported(tmp_path, small_workload):
    fairness.main(["--out", str(tmp_path), "--max-tokens", "64", "--prompt-words", "32"])
    report = (tmp_path / "results.md").read_text(encoding="utf-8")
    assert "64 output tokens (EOS ignored)" in report and "32 repeated words" in report
    with pytest.raises(SystemExit):
        fairness.main(["--out", str(tmp_path / "x"), "--max-tokens", "0"])


def test_distinct_prompts_are_unique_and_reported(tmp_path, small_workload, monkeypatch):
    seen = []
    real_post = fairness.aiohttp.ClientSession.post

    def spy(self, url, **kwargs):
        if "X-Group" in (kwargs.get("headers") or {}):
            seen.append(kwargs["json"]["prompt"])
        return real_post(self, url, **kwargs)

    monkeypatch.setattr(fairness.aiohttp.ClientSession, "post", spy)
    fairness.main(["--out", str(tmp_path), "--prompt-words", "3", "--distinct-prompts"])
    assert seen and all(p.startswith("request ") and p.endswith("fixture fixture fixture") for p in seen)
    assert len(set(seen)) == len(seen)
    assert "share no cached prefix" in (tmp_path / "results.md").read_text(encoding="utf-8")
