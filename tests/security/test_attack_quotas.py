"""Attacks on fair access: getting more of the GPU than the tenant's limits allow, or hiding its use."""
import asyncio

import pytest

from conftest import bearer, digest, raw, request_bytes
from test_attack_gateway import PATHS, post, rows

CHAT = PATHS[1]


def policy(tmp_path, text):
    (tmp_path / "policy.yaml").write_text(text, encoding="utf-8")
    return {"policy_path": str(tmp_path / "policy.yaml")}


@pytest.mark.parametrize("body", [
    {"prompt": ["x"] * 5}, {"prompt": [[1, 2]] * 5}, {"prompt": "x", "n": 5}, {"prompt": "x", "best_of": 5},
    {"prompt": ["x"] * 3, "n": 2}])
def test_one_request_cannot_hold_more_sequences_than_the_limit(gateway, body):
    """Quota: packing many generations into one request, so that an in-flight limit of 4 counts it as one."""
    async def run():
        async with gateway(group_limits={"alpha": 4}) as (client, url, keys, upstream, _):
            assert (await post(client, url, bearer(keys["alpha"]), body))[0] == 400
            assert upstream.bodies == []
            assert (await post(client, url, bearer(keys["alpha"]), {"prompt": [1, 2, 3, 4, 5, 6]}))[0] == 200  # One prompt.
            for _ in range(3):  # Slots are given back.
                assert (await post(client, url, bearer(keys["alpha"]), {"prompt": ["x"] * 4}))[0] == 200
            assert (await post(client, url, bearer(keys["beta"]), body))[0] == 200
    asyncio.run(run())


@pytest.mark.parametrize("path, body", [
    (PATHS[0], {"max_tokens": 50, "n": 3}), (PATHS[0], {"max_tokens": 60, "prompt": ["x", "y"]}),
    (PATHS[0], {"max_tokens": 200, "max_completion_tokens": 1}), (CHAT, {"max_tokens": 200, "max_completion_tokens": None}),
    (CHAT, {"max_tokens": 200, "max_completion_tokens": 0})])
def test_the_whole_possible_output_is_reserved(gateway, tmp_path, path, body):
    """Quota: spelling a large output so that only a small part is held against the budget while the request runs."""
    async def run():
        async with gateway(**policy(tmp_path, "daily_token_budget: {alpha: 100}")) as (client, url, keys, upstream, _):
            upstream.gate = asyncio.Event()
            first = asyncio.create_task(post(client, url, bearer(keys["alpha"]), {"prompt": "x", **body}, path))
            await asyncio.wait_for(upstream.arrived.wait(), 5)
            second = await post(client, url, bearer(keys["alpha"]))
            upstream.gate.set()
            assert (await first)[0] == 200 and second[0] == 429
    asyncio.run(run())


@pytest.mark.parametrize("field", ["max_tokens", "max_completion_tokens", "n", "best_of"])
@pytest.mark.parametrize("value", ["100", 100.0, True, [1], 10 ** 400, 2 ** 31, -1])
def test_unreadable_or_huge_counts_are_refused(gateway, tmp_path, field, value):
    """Quota: counts that vLLM would convert but the Gateway would not count, and counts that overflow a float."""
    async def run():
        async with gateway(**policy(tmp_path, "tokens_per_minute: {alpha: 100}")) as (client, url, keys, upstream, _):
            assert (await post(client, url, bearer(keys["alpha"]), {"prompt": "x", field: value}, CHAT))[0] == 400
            assert upstream.bodies == []
    asyncio.run(run())


def test_a_missing_cap_gets_the_configured_one(gateway, tmp_path):
    """Quota: leaving out max_tokens on a chat, which lets vLLM fill the whole context while one token is reserved."""
    async def run():
        limits = policy(tmp_path, "daily_token_budget: {alpha: 1000}")
        async with gateway(default_max_tokens=70, **limits) as (client, url, keys, upstream, _):
            for body in ({}, {"max_tokens": None}, {"max_tokens": 9}):
                assert (await post(client, url, bearer(keys["alpha"]), body, CHAT))[0] == 200
            assert (await post(client, url, bearer(keys["beta"]), {}, CHAT))[0] == 200
            assert [body.get("max_tokens") for body in upstream.bodies] == [70, 70, 9, None]
    asyncio.run(run())


def test_a_tenant_cannot_ask_for_longer_answers_than_its_ceiling(gateway, tmp_path):
    """Quota: one endless generation, which holds KV cache for minutes while the in-flight limit counts one request."""
    async def run():
        async with gateway(default_max_tokens=500, **policy(tmp_path, "max_output_tokens: {alpha: 100}")) as (client, url, keys, upstream, _):
            for path, body in ((CHAT, {"max_tokens": 101}), (CHAT, {"max_completion_tokens": 101, "max_tokens": 5}),
                               (PATHS[0], {"max_completion_tokens": 5, "max_tokens": 101})):
                assert (await post(client, url, bearer(keys["alpha"]), {"prompt": "x", **body}, path))[0] == 400
            assert upstream.bodies == []
            for path, body in ((CHAT, {"max_tokens": 100}), (CHAT, {"model": "m"}), (PATHS[0], {"max_tokens": None}),
                               (CHAT, {"max_completion_tokens": 0}), (PATHS[0], {"prompt": "x"})):
                assert (await post(client, url, bearer(keys["alpha"]), body, path))[0] == 200
            assert [body.get("max_tokens") for body in upstream.bodies] == [100, 100, 100, 100, None]
            assert (await post(client, url, bearer(keys["beta"]), {"max_tokens": 5000}, CHAT))[0] == 200
    asyncio.run(run())


@pytest.mark.parametrize("caps, kept", [({"max_tokens": 1}, 1), ({}, None), ({"max_tokens": None}, 100)])
def test_a_chats_cap_does_not_lift_the_ceiling_of_a_completion(gateway, tmp_path, caps, kept):
    """Quota: max_completion_tokens on /v1/completions. It is not a field of that route, yet vLLM 0.11.1 lets it overrule max_tokens."""
    async def run():
        async with gateway(**policy(tmp_path, "max_output_tokens: {alpha: 100}")) as (client, url, keys, upstream, _):
            body = {"prompt": "x", "max_completion_tokens": 5000, **caps}
            assert (await post(client, url, bearer(keys["alpha"]), body))[0] == 200
            assert "max_completion_tokens" not in upstream.bodies[0] and upstream.bodies[0].get("max_tokens") == kept
    asyncio.run(run())


@pytest.mark.parametrize("value", ["{alpha: 0}", "{alpha: 1.5}", "[alpha]", "{alpha: true}"])
def test_a_wrong_ceiling_stops_the_start(gateway, tmp_path, value):
    """Quota: a typing mistake in the policy file must not silently remove the ceiling."""
    async def run():
        with pytest.raises(ValueError, match="max_output_tokens"):
            async with gateway(**policy(tmp_path, f"max_output_tokens: {value}")):
                pass
    asyncio.run(run())


def usage(prompt, output):
    return {"prompt_tokens": prompt, "completion_tokens": output}


@pytest.mark.parametrize("stream", [True, False])
def test_hanging_up_before_the_end_is_still_charged(gateway, tmp_path, stream):
    """Quota: reading almost everything and disconnecting before the final usage report, to pay nothing."""
    async def run():
        async with gateway(**policy(tmp_path, "daily_token_budget: {alpha: 60}")) as (client, url, keys, upstream, log):
            upstream.gate = asyncio.Event()
            # As vLLM 0.11.1 reports it: per choice, here two prompts with n=2.
            upstream.events = [{"choices": [{"index": index, "text": "x"}], "usage": usage(8, count)}
                               for index, count in ((0, 1), (1, 9), (2, 10), (3, 11), (0, 12))]
            body = {"prompt": ["a", "b"], "n": 2, "max_tokens": 1, "stream": stream}
            request = client.post(url + PATHS[0], json=body, headers=bearer(keys["alpha"]))
            task = asyncio.create_task(request.__aenter__())
            await asyncio.wait_for(upstream.sent.wait(), 5)
            await asyncio.sleep(0.1)
            if stream:
                (await task).close()
            else:
                task.cancel()
            for _ in range(100):
                if rows(log):
                    break
                await asyncio.sleep(0.02)
            assert upstream.bodies[0]["stream_options"]["continuous_usage_stats"] is True
            row, = rows(log)
            assert (row["status"], row["prompt_tokens"], row["output_tokens"]) == ("error", 16, 42)
            upstream.gate.set()
            assert (await post(client, url, bearer(keys["alpha"])))[0] == 200
            assert (await post(client, url, bearer(keys["alpha"])))[0] == 429
            await post(client, url, bearer(keys["beta"]))
            assert "continuous_usage_stats" not in upstream.bodies[-1]["stream_options"]
    asyncio.run(run())


def test_priority_is_refused(gateway):
    """Quota: jumping the vLLM queue with the priority field."""
    async def run():
        async with gateway() as (client, url, keys, upstream, _):
            for value in (-1, 5, "-1"):
                assert (await post(client, url, bearer(keys["alpha"]), {"prompt": "x", "priority": value}))[0] == 400
            assert upstream.bodies == []
            assert (await post(client, url, bearer(keys["alpha"]), {"prompt": "x", "priority": 0}))[0] == 200
    asyncio.run(run())


def test_prefix_cache_is_separate_for_each_tenant(gateway):
    """Cross-tenant: timing a guessed prompt to learn whether another tenant sent it. The cache salt must be the Gateway's."""
    async def run():
        async with gateway() as (client, url, keys, upstream, _):
            async def salt(name, **body):
                assert (await post(client, url, bearer(keys[name]), {"prompt": "x", **body}))[0] == 200
                return upstream.bodies[-1]["cache_salt"]
            alpha, beta = await salt("alpha"), await salt("beta")
            assert alpha == await salt("alpha") != beta
            assert beta not in {await salt("alpha", cache_salt=value) for value in (beta, "beta", "x")}
            assert await salt("alpha", cache_salt="x") == await salt("alpha", cache_salt="x") != alpha
            for value in ("", 5, ["x"]):
                assert (await post(client, url, bearer(keys["alpha"]), {"prompt": "x", "cache_salt": value}))[0] == 400
        async with gateway(isolate_prefix_cache=False) as (client, url, keys, upstream, _):
            assert (await post(client, url, bearer(keys["alpha"])))[0] == 200
            assert "cache_salt" not in upstream.bodies[-1]
    asyncio.run(run())


def test_only_a_probe_key_may_mark_probes(gateway, vault):
    """Hiding: X-Probe: 1 from an ordinary tenant, to keep its slow requests out of the SLO figures."""
    probe = vault.key()
    record = {"name": "probe", "scopes": ["infer", "probe"], "keys": [{"id": "k", "sha256": digest(probe)}]}

    async def run():
        async with gateway([record]) as (client, url, keys, _, log):
            for key in (keys["alpha"], probe):
                assert (await post(client, url, {**bearer(key), "X-Probe": "1"}))[0] == 200
            assert [(row["group"], row["probe"]) for row in rows(log)] == [("alpha", "0"), ("probe", "1")]
    asyncio.run(run())


@pytest.mark.parametrize("path, body", [
    (CHAT, {"messages": [{"role": "user", "content": "x"}], "tools": [{"function": {"description": "x" * 4000}}]}),
    (CHAT, {"messages": [{"role": "user", "content": "x"}], "documents": [{"text": "x" * 4000}]}),
    (PATHS[0], {"prompt": [1] * 1000 + [True]}), (PATHS[0], {"prompt": [[1] * 1000 + [5.0]]})])
def test_a_prompt_cannot_hide_its_size(gateway, tmp_path, path, body):
    """Quota: moving a long prompt to a field, or a spelling, that vLLM reads and the Gateway does not count."""
    async def run():
        async with gateway(**policy(tmp_path, "tokens_per_minute: {alpha: 500}"), extra_request_fields=["tools", "documents"]) as (
                client, url, keys, upstream, _):
            upstream.gate = asyncio.Event()
            first = asyncio.create_task(post(client, url, bearer(keys["alpha"]), {"max_tokens": 1, **body}, path))
            await asyncio.wait_for(upstream.arrived.wait(), 5)
            second = await post(client, url, bearer(keys["alpha"]))
            upstream.gate.set()
            assert (await first)[0] == 200 and second[0] == 429
    asyncio.run(run())


def test_an_endless_answer_does_not_pass_as_short_in_the_fair_queue(gateway):
    """Queue: a chat without max_tokens would count as one token of service and go before honest requests."""
    async def run():
        async with gateway(default_max_tokens=70, fair_queue={"max_pending_tokens": 100}) as (client, url, keys, upstream, _):
            assert (await post(client, url, bearer(keys["alpha"]), {"model": "m"}, CHAT))[0] == 200
            assert upstream.bodies[0]["max_tokens"] == 70
    asyncio.run(run())


def test_hanging_up_in_the_fair_queue_blocks_nobody(gateway):
    """Queue: joining the line many times and hanging up, to leave places taken that are never given back."""
    async def run():
        async with gateway(fair_queue={"max_pending_tokens": 10}) as (client, url, keys, upstream, _):
            upstream.gate = asyncio.Event()
            first = asyncio.create_task(post(client, url, bearer(keys["alpha"]), {"prompt": [1] * 10}))
            await asyncio.wait_for(upstream.arrived.wait(), 5)
            waiting = [asyncio.create_task(post(client, url, bearer(keys["alpha"]), {"prompt": [1] * 10})) for _ in range(50)]
            await asyncio.sleep(0.2)
            for task in (first, *waiting):
                task.cancel()
            await asyncio.gather(first, *waiting, return_exceptions=True)
            upstream.gate.set()
            assert (await asyncio.wait_for(post(client, url, bearer(keys["beta"]), {"prompt": [1] * 10}), 5))[0] == 200
            async with client.get(url + "/metrics") as reply:
                assert 'gateway_fair_queue_waiting{group="alpha"} 0.0' in await reply.text()
    asyncio.run(run())


# Request log and metrics

def test_client_text_in_the_request_log_is_bounded(gateway):
    """Abuse: filling the disk, or smuggling a prompt into the log, through the model name and the trace header."""
    async def run():
        async with gateway() as (client, url, keys, _, log):
            for headers, body in (({}, {"prompt": "x", "model": "m" * 900_000}), ({"X-Trace-Id": "t" * 7000}, None),
                                  ({"X-Trace-Id": "two words"}, None)):
                assert (await post(client, url, {**bearer(keys["alpha"]), **headers}, body))[0] == 200
            status, reply = await raw(url, request_bytes("POST", PATHS[0], f"Authorization: Bearer {keys['alpha']}",
                                                         "X-Trace-Id: \xff", body=b'{"prompt": "x"}'))
            assert status == 200 and b"\xff" not in reply and b"\xed" not in reply
            assert log.stat().st_size < 4000
            assert all(len(row["trace_id"]) == 36 for row in rows(log))
            async with client.post(url + PATHS[0], json={"prompt": "x"},
                                   headers={**bearer(keys["alpha"]), "X-Trace-Id": "fit-0:a.b/c"}) as reply:
                assert reply.headers["X-Trace-Id"] == "fit-0:a.b/c"
    asyncio.run(run())


@pytest.mark.parametrize("charset", ["nope", "zlib_codec", "utf-7"])
def test_unknown_charset_is_a_client_error(gateway, charset):
    """Abuse: a body charset that Python cannot decode."""
    async def run():
        async with gateway() as (client, url, keys, upstream, _):
            headers = {**bearer(keys["alpha"]), "Content-Type": f"application/json; charset={charset}"}
            async with client.post(url + PATHS[0], data=b"{+", headers=headers) as reply:
                assert reply.status == 400
            assert upstream.bodies == []
    asyncio.run(run())


@pytest.mark.parametrize("group", ["\xff\xfe", "g" * 129, "a\tb"])
def test_open_mode_group_cannot_break_the_metrics(gateway, group):
    """Abuse: with auth off, one X-Group that is not valid text used to make /metrics fail until a restart."""
    async def run():
        async with gateway(auth="off", tenants=[]) as (client, url, _, upstream, _):
            status, _ = await raw(url, request_bytes("POST", PATHS[0], f"X-Group: {group}", body=b'{"prompt": "x"}'))
            assert status == 400 and upstream.bodies == []
            async with client.get(url + "/metrics") as reply:
                assert reply.status == 200
    asyncio.run(run())
