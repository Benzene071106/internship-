"""Requests that use known flaws of vLLM 0.11.1. The Gateway must refuse them before vLLM sees them."""
import asyncio

import pytest

from conftest import bearer
from gateway.request_fields import check, parse_fields
from test_attack_gateway import PATHS, post

COMPLETION, CHAT = PATHS[0], PATHS[1]
SAY = [{"role": "user", "content": "hi"}]


def image(kind):
    return [{"role": "user", "content": [{"type": "text", "text": "look"}, {"type": kind, kind: {"url": "http://10.0.0.1/x"}}]}]


ATTACKS = {
    "CVE-2026-55574 a regex that never finishes compiling": (COMPLETION, {"structured_outputs": {"regex": "(a+)+$"}}),
    "the same regex under its old name": (COMPLETION, {"guided_regex": "(a+)+$"}),
    "the same regex inside a JSON schema": (CHAT, {"messages": SAY, "response_format": {
        "type": "json_schema", "json_schema": {"name": "x", "schema": {"type": "string", "pattern": "(a+)+$"}}}}),
    "the same regex inside a tool": (CHAT, {"messages": SAY, "tools": [{"type": "function", "function": {"name": "f"}}]}),
    "CVE-2026-93840 token ids past the output": (COMPLETION, {"allowed_token_ids": [10**6]}),
    "CVE-2026-93989 bad words that corrupt other requests": (COMPLETION, {"bad_words": ["x"]}),
    "logit bias by token id": (COMPLETION, {"logit_bias": {"999999": 1}}),
    "CVE-2026-94626 memory without bound": (COMPLETION, {"kv_transfer_params": {"tp_size": 10**9}}),
    "CVE-2026-56340 a harmful tensor": (COMPLETION, {"prompt_embeds": "AAAA"}),
    "CVE-2026-34756 a huge number of completions": (COMPLETION, {"n": 10**6}),
    "CVE-2026-115916 a token id equal to the vocabulary size": (COMPLETION, {"prompt": [5, 151936]}),
    "the same token id written as a number with a point": (COMPLETION, {"prompt": [5, 151936.0]}),
    "numbers written as text": (COMPLETION, {"temperature": "NaN"}),
    "a huge number of completions written as text": (COMPLETION, {"n": "1000000"}),
    "a huge number of completions with a point": (COMPLETION, {"n": 1000000.0}),
    "a best_of written as text": (COMPLETION, {"best_of": "1000000"}),
    "a negative token id in a batch": (COMPLETION, {"prompt": [[5], [-1]]}),
    "CVE-2026-24779 an image from an internal address": (CHAT, {"messages": image("image_url")}),
    "CVE-2026-22778 a video that runs code": (CHAT, {"messages": image("video_url")}),
    "a file reference hidden in a text part": (CHAT, {"messages": [{"role": "user", "content": [
        {"type": "text", "text": "x", "image_url": "http://10.0.0.1/"}]}]}),
    "code chosen by the request": (CHAT, {"messages": SAY, "mm_processor_kwargs": {"code_revision": "evil"}}),
}


@pytest.mark.parametrize("path, body", ATTACKS.values(), ids=ATTACKS.keys())
def test_a_request_that_uses_a_known_flaw_never_reaches_vllm(gateway, path, body):
    """Abuse: one ordinary API call that crashes the engine, runs code in it or changes the answers of other tenants."""
    async def run():
        async with gateway(vocab_size=151936) as (client, url, keys, upstream, _):
            assert (await post(client, url, bearer(keys["alpha"]), body, path))[0] == 400
            assert upstream.bodies == []
    asyncio.run(run())


@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity", "1e999"])
def test_numbers_that_are_not_finite_never_reach_vllm(gateway, number):
    """CVE-2026-54235: Python's JSON reader accepts NaN, and vLLM's own limits do not catch it."""
    async def run():
        async with gateway() as (client, url, keys, upstream, _):
            async with client.post(url + COMPLETION, headers=bearer(keys["alpha"]),
                                   data=f'{{"prompt": "x", "temperature": {number}}}') as reply:
                assert reply.status == 400 and "finite" in await reply.text()
            assert upstream.bodies == []
    asyncio.run(run())


def test_ordinary_text_requests_still_pass(gateway):
    async def run():
        async with gateway(vocab_size=151936, extra_request_fields=["tools"]) as (client, url, keys, upstream, _):
            for path, body in ((COMPLETION, {"prompt": [5, 151935], "temperature": 0.7, "stop": ["x"], "seed": 1, "n": 2}),
                               (CHAT, {"messages": [{"role": "user", "content": [{"type": "text", "text": "hi"}]}],
                                       "response_format": {"type": "json_object"}, "tools": []})):
                assert (await post(client, url, bearer(keys["alpha"]), body, path))[0] == 200
            assert len(upstream.bodies) == 2
    asyncio.run(run())


@pytest.mark.parametrize("data", [{"extra_request_fields": "tools"}, {"extra_request_fields": [1]}, {"vocab_size": 0}, {"vocab_size": "9"}])
def test_wrong_settings_stop_the_start(data):
    with pytest.raises(ValueError):
        parse_fields(data)


def test_the_refusal_does_not_repeat_a_long_field_name():
    with pytest.raises(ValueError) as refused:
        check({"x" * 5000: 1})
    assert len(str(refused.value)) < 100
