"""Tests for the operator app (app/core.js). Needs Node.js on PATH; skipped otherwise."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = (ROOT / "app" / "core.js").as_posix()
FIXTURE = ROOT / "tests" / "fixtures" / "sample_metrics.jsonl"
LABEL = "REPLAY \u2014 not live GPU traffic"
LIVE = "LIVE \u2014 gateway and vLLM scrape"
STALE = "LIVE \u2014 STALE: gateway or vLLM not ready"
NA = "not available yet"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="Node.js not installed")


def js(expr, stdin=""):
    """Evaluate a JS expression with `C` = core.js and `input` = stdin text; return JSON."""
    script = (
        f"const C=require({json.dumps(CORE)});"
        "let input='';process.stdin.on('data',d=>input+=d).on('end',()=>{"
        f"process.stdout.write(JSON.stringify({expr}));}});"
    )
    out = subprocess.run(["node", "-e", script], input=stdin, capture_output=True,
                         text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


def test_parser_empty_file():
    r = js("C.parseJsonl(input)", "")
    assert r == {"records": [], "errors": [], "lines": 0}
    assert js("C.parseJsonl(input)", "\n  \n")["records"] == []


def test_parser_bad_line_does_not_crash():
    text = '{"t":"a"}\nthis is not json\n[1,2]\n{"t":"b"}\n'
    r = js("C.parseJsonl(input)", text)
    assert [x["t"] for x in r["records"]] == ["a", "b"]
    assert [e["line"] for e in r["errors"]] == [2, 3]


def test_parser_missing_fields():
    r = js("C.parseJsonl(input)", '{"t":"x"}\n{"groups":{"g":{"req_s":1}}}\n')
    assert len(r["records"]) == 2 and r["errors"] == []
    html = js("C.renderLive(C.latest(C.parseJsonl(input).records))", '{"groups":{"g":{"req_s":1}}}')
    assert "1.00 req/s" in html and html.count(NA) >= 4  # ttft, itl, kv, alerts


def test_missing_metrics_show_not_available_yet():
    for fn in ("renderLive", "renderPreflight", "renderBlame"):
        html = js(f"C.{fn}(null)")
        assert NA in html
    html = js("C.renderLive({groups:{g:{req_s:null,ttft_p95_ms:'x'}}})")
    assert html.count(NA) >= 5
    assert "NaN" not in html and "undefined" not in html


def test_non_live_frames_keep_replay_label():
    # Replay, missing, unknown or malformed sources never claim live traffic.
    records = ["null", "{}", "{groups:{}}", "{sample:true}", "{source:'replay'}",
               "{source:'imported'}", "{source:'LIVE'}", "{source:5}", "[1]"]
    for rec in records:
        for fn in ("renderLive", "renderPreflight", "renderBlame"):
            html = js(f"C.{fn}({rec})")
            assert LABEL in html and LIVE not in html, (fn, rec)
    # Before any data loads, the page shows the replay label.
    assert LABEL in (ROOT / "app" / "index.html").read_text(encoding="utf-8")
    assert js("C.REPLAY_LABEL") == LABEL


def test_live_frame_shows_live_label():
    for rec in ("{source:'live'}", "{source:'live',stale:false}"):
        for fn in ("renderLive", "renderPreflight", "renderBlame"):
            html = js(f"C.{fn}({rec})")
            assert LIVE in html and LABEL not in html and STALE not in html, (fn, rec)
    assert js("C.sourceLabel({source:'live'})") == {"kind": "live", "text": LIVE}


def test_stale_live_frame_says_stale():
    for fn in ("renderLive", "renderPreflight", "renderBlame"):
        html = js(f"C.{fn}({{source:'live',stale:true}})")
        assert STALE in html and LABEL not in html, fn
    # Only an explicit true marks a frame stale.
    assert js("C.sourceLabel({source:'live',stale:'yes'})")["kind"] == "live"


def test_live_sample_frame_keeps_sample_warning():
    html = js("C.renderLive({source:'live',sample:true})")
    assert LIVE in html and "SAMPLE DATA" in html


def test_fixture_is_labelled_sample_and_renders_values():
    text = FIXTURE.read_text(encoding="utf-8")
    lines = [json.loads(line) for line in text.splitlines() if line.strip()]
    assert lines and all(r.get("sample") is True and "SAMPLE" in r["_note"] for r in lines)
    html = js("C.renderLive(C.latest(C.parseJsonl(input).records))", text)
    assert "SAMPLE DATA" in html and "TTFTBurnFast" in html
    blame = js("C.renderBlame(C.latest(C.parseJsonl(input).records))", text)
    assert "2 min 0 s" in blame  # 120 s ETA from the last fixture line


def test_forecast_none_is_not_a_fake_number():
    html = js("C.renderBlame({forecast:{kv:0.8,kv_in_60s:1.7,eta_s:13.3,warning:true,evidence:'simulation only'}})")
    assert "Slow first tokens expected" in html and "13" in html and "simulation only" in html
    html = js("C.renderBlame({forecast:{kv:0.2,kv_in_60s:0.2,eta_s:null,warning:false,evidence:'simulation only'}})")
    assert "No trouble expected" in html
    html = js("C.renderBlame({trend:{slo_breach_eta_s:null,eta_low_s:null,eta_high_s:null,confidence:'INSUFFICIENT_DATA'}})")
    assert "insufficient history" in html and NA in html
    assert NA in js("C.renderBlame({trend:{}})")


def test_change_file_without_verdict_is_not_invented():
    r = js("C.evaluateChange({change:'x'})")
    assert r["verdict"] is None
    assert NA in js("C.renderChange(C.evaluateChange({change:'x'}),'c.json')")
    assert js("C.evaluateChange({verdict:'RISKY',reason:'r'})")["verdict"] == "RISKY"


def test_html_is_escaped():
    html = js("C.renderLive({groups:{'<img src=x>':{}},alerts:[{name:'<b>',group:'g',level:'warn'}]})")
    assert "<img" not in html and "&lt;img" in html