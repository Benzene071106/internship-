"""A limit in gateway.yaml takes effect while the Gateway runs, also for requests that already wait."""
import asyncio
from contextlib import asynccontextmanager

from aiohttp import ClientSession, web
import pytest
import yaml

from gateway.app import create_app, load_config
from test_gateway import logs, serve
from test_gateway_auth import gateway, keys, post  # noqa: F401 (keys is a fixture)


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr("gateway.app.AUTH_RELOAD_SECONDS", 0.03)


def save(path, data):
    new = path.with_suffix(".new")
    new.write_text(yaml.safe_dump(data), encoding="utf-8")
    new.replace(path)
    return load_config(path).digest


async def metrics(client, url):
    async with client.get(url + "/metrics") as reply:
        return await reply.text()


async def until(check):
    async with asyncio.timeout(3):
        while not await check():
            await asyncio.sleep(0.01)


@asynccontextmanager
async def live(tmp_path, keys, answer, mode="off"):
    """A Gateway in front of a server that answers with `answer(response)`."""
    async def upstream(request):
        await request.read()
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        await answer(response)
        return response

    app = web.Application()
    app.router.add_post("/v1/completions", upstream)
    async with gateway(tmp_path, keys, mode=mode) as (_, _, path, data), serve(app) as data["upstream_url"], ClientSession() as client:
        save(path, data)
        async with serve(create_app(load_config(path))) as url:
            yield client, url, path, data


PIECE, DONE = b'data: {"choices":[{"index":0,"text":"a","finish_reason":null}]}\n\n', b"data: [DONE]\n\n"


def in_use(client, url, digest):
    async def check():
        return f'gateway_config_info{{digest="{digest}"}} 1.0' in await metrics(client, url)
    return until(check)


@pytest.mark.parametrize("mode", ["off", "required"])
def test_a_new_limit_refuses_the_newest_waiting_requests_and_nobody_else(tmp_path, keys, mode):
    async def run():
        received, release = asyncio.Queue(), asyncio.Event()

        async def answer(response):
            received.put_nowait(None)
            await release.wait()
            await response.write(PIECE + DONE)

        async with live(tmp_path, keys, answer, mode) as (client, url, path, data):
            def send(team):
                return asyncio.create_task(post(client, url, keys[team] if mode == "required" else None, headers={"X-Group": team}))

            flood = []
            for _ in range(5):
                flood.append(send("alpha"))
                await received.get()
            other = send("beta")
            await received.get()
            await in_use(client, url, save(path, {**data, "group_limits": {"alpha": 2}}))
            assert [reply[0] for reply in await asyncio.wait_for(asyncio.gather(*flood[2:]), 3)] == [429] * 3
            assert (await send("alpha"))[0] == 429, "the two that still wait fill the limit"
            assert not other.done()
            release.set()
            assert [reply[0] for reply in await asyncio.gather(*flood[:2], other)] == [200] * 3
            assert (await send("alpha"))[0] == 200, "their places are free again"

            await in_use(client, url, save(path, data))
            assert [reply[0] for reply in await asyncio.gather(*(send("alpha") for _ in range(5)))] == [200] * 5
        rows = logs(tmp_path / "requests.jsonl")
        assert sum(row["http_code"] == 429 for row in rows) == 4
    asyncio.run(run())


def test_an_answer_that_has_begun_is_never_cut(tmp_path, keys):
    async def run():
        go = asyncio.Event()

        async def answer(response):
            await response.write(PIECE)
            await go.wait()
            await response.write(PIECE + DONE)

        async with live(tmp_path, keys, answer) as (client, url, path, data):
            async with client.post(url + "/v1/completions", json={"prompt": "x", "stream": True}, headers={"X-Group": "alpha"}) as reply:
                first = await reply.content.readany()
                await in_use(client, url, save(path, {**data, "group_limits": {"alpha": 0}}))
                go.set()
                assert first + await reply.read() == PIECE + PIECE + DONE
            assert (await post(client, url, headers={"X-Group": "alpha"}))[0] == 429
    asyncio.run(run())


def test_a_bad_limit_keeps_the_last_good_one_and_other_settings_wait_for_a_restart(tmp_path, keys, caplog):
    async def run():
        async with gateway(tmp_path, keys, mode="off", limits={"alpha": 0}) as (client, url, path, data):
            running = load_config(path).digest
            path.write_text(yaml.safe_dump({**data, "group_limits": {"alpha": "many"}}), encoding="utf-8")

            async def failed():
                return "gateway_auth_reload_failures_total 0.0" not in await metrics(client, url)
            await until(failed)
            assert (await post(client, url, headers={"X-Group": "alpha"}))[0] == 429

            save(path, {**data, "group_limits": {}, "timeout_s": 5})

            async def free():
                return (await post(client, url, headers={"X-Group": "alpha"}))[0] == 200
            await until(free)
            assert "need a restart" in caplog.text
            assert f'digest="{running}"' in await metrics(client, url), "the file is not what runs"
    asyncio.run(run())


def test_groups_without_requests_leave_nothing_behind(tmp_path, keys):
    from gateway.app import Gateway

    async def run():
        made = []
        original = Gateway.__init__

        def remember(self, *args, **kwargs):
            original(self, *args, **kwargs)
            made.append(self)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(Gateway, "__init__", remember)
            async with gateway(tmp_path, keys, mode="off") as (client, url, _, _):
                for number in range(5):
                    assert (await post(client, url, headers={"X-Group": f"team {number}"}))[0] == 200
                assert not made[0].group_active and not made[0].waiting
    asyncio.run(run())
