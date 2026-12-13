import asyncio

import pytest

from bench import crosscheck
from stress.mock_vllm import app, serve


@pytest.mark.parametrize(("fault", "reason"), [
    ("empty-done", "stream_done_before_text"),
    ("usage-only", "stream_usage_without_text"),
    ("empty-text", "stream_empty_text"),
    ("nontext-choice", "stream_nontext_choice"),
    ("missing-done", "stream_missing_done"),
    ("malformed-event", "malformed_sse_event"),
    ("malformed-choice", "malformed_sse_event"),
    ("nonstring-text", "malformed_sse_event"),
    ("malformed-usage", "malformed_sse_event"),
    ("malformed", "malformed_sse_json"),
    ("stream-error", "stream_upstream_error"),
    ("503", "http_503"),
])
def test_missing_ttft_has_exclusion_reason(fault, reason):
    async def check():
        async with serve(app(fault_for_prompt=lambda prompt: fault if prompt == "scored-fault" else "")) as base:
            return await crosscheck.run(base, "mock", 2, 2, ["warmup", "scored-fault"], "fixture")

    result = asyncio.run(check())
    assert result["completed"] == result["ttft_samples_client"] == 1
    assert result["failed"] == 1 and result["valid"] == "False"
    assert result["ttfts_s"][1] is None
    assert result["request_failures"] == {reason: 1}
    assert f"{reason}=1" in result["invalid_reason"]


@pytest.mark.parametrize("mode", ["empty-first", "cr-only", "multiline-sse"])
def test_valid_framing_and_empty_opening_event_preserve_ttft(mode):
    async def check():
        async with serve(app(fault_for_prompt=lambda _: mode)) as base:
            return await crosscheck.run(base, "mock", 2, 2, ["warmup", "scored"], "fixture")

    result = asyncio.run(check())
    assert result["completed"] == 2 and result["valid"] == "True"
    assert result["request_failures"] == {}
    assert result["invalid_reason"] == ""
