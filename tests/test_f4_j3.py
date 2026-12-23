"""J3: the same F4 rule on latencies measured on the GPU."""
import asyncio
import json

from aiohttp import web
import pytest

from forecast import j3

@pytest.fixture(autouse=True)
def alone_on_the_gpu(monkeypatch):
    """That check has its own tests in test_dgx_faults.py."""
    monkeypatch.setattr(j3, "require_alone", lambda _: None)



def test_episodes_are_cut_around_breaches_and_near_misses():
    pytest.importorskip("enginesim")
    # Quiet traffic with one flood at 2000 s that fills the cache, and a smaller one at 4000 s that does not.
    requests = [(i * 2.0, 300, 50, "") for i in range(3000)]
    requests += [(2000 + i * 0.05, 1500, 900, "") for i in range(900)] + [(4000 + i * 0.05, 900, 600, "") for i in range(260)]
    found = j3.find_episodes(sorted(requests))
    assert [kind for kind, _ in found] == ["breach", "near miss"]
    assert 2000 < found[0][1] + j3.BEFORE_S < 2120 and 4000 < found[1][1] + j3.BEFORE_S < 4120


def test_replay_sends_the_plan_on_time_and_scoring_reads_it_back(tmp_path):
    state = {"active": 0, "seen": []}

    async def complete(request):
        body = await request.json()
        state["seen"].append((len(body["prompt"]), body["max_tokens"], body["min_tokens"], body["ignore_eos"], body["cache_salt"]))
        state["active"] += 1
        response = web.StreamResponse()
        await response.prepare(request)
        for chunk in ('{"choices":[{"text":"a"}]}', '{"choices":[{"text":"b"}],"usage":{"completion_tokens":2}}', "[DONE]"):
            await response.write(f"data: {chunk}\n\n".encode())
        state["active"] -= 1
        return response

    async def metrics(_):
        return web.Response(text=f"vllm:kv_cache_usage_perc 0.25\nvllm:num_requests_running {state['active']}\nvllm:num_requests_waiting 0\n")

    async def scenario():
        app = web.Application()
        app.add_routes([web.post("/v1/completions", complete), web.get("/metrics", metrics)])
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        episodes = [{"id": 0, "kind": "breach", "requests": [[i * 0.02, 5 + i, 2] for i in range(30)], "seconds": 1.0},
                    {"id": 1, "kind": "near miss", "requests": [[0.1, 7, 2]], "seconds": 0.5}]
        try:
            await j3.replay(f"http://127.0.0.1:{port}", "m", episodes, tmp_path, tick_s=0.1)
        finally:
            await runner.cleanup()

    asyncio.run(scenario())
    assert len(state["seen"]) == 31 and (5, 2, 2, True) in {one[:4] for one in state["seen"]}
    assert len({salt for *_, salt in state["seen"]}) == 31  # no prefix cache hits
    rows = [json.loads(line) for line in (tmp_path / "requests.jsonl").read_text().splitlines()]
    late = [row["sent_s"] - row["planned_s"] for row in rows]
    # Windows' event loop clock moves in 15.6 ms steps, so a sleep there can end two steps early.
    assert min(late) > -0.032 and max(late) < 0.2
    assert min(row["ttft_s"] for row in rows) > 0
    worlds = j3.load(tmp_path)
    assert len(worlds) == 2 and len(worlds[0].arrival) == 30 and set(worlds[0].series.kv) == {0.25}


def test_no_verdict_without_enough_breaches():
    row = {"onsets": 3, "cache_onsets": 3, "cache_warned": 3, "precision": 0.6, "median_lead_s": 40, "useful_f1": 1}
    assert j3.verdict({"F4 v3": row, "rival": row}, auc=0.9) == "NO VERDICT"
    row = {**row, "cache_onsets": 9, "cache_warned": 6}
    assert j3.verdict({"F4 v3": row, "rival": {**row, "useful_f1": 0.4}}, auc=0.9) == "PASS"
    assert j3.verdict({"F4 v3": row, "rival": row}, auc=0.9) == "FAIL"      # no better than a simple rule
    assert j3.verdict({"F4 v3": row, "rival": {**row, "useful_f1": 0.4}}, auc=0.7) == "FAIL"


def run_folder(tmp_path, *, status="COMPLETE", errors=0):
    """One episode: the cache fills between 300 and 360 s, and requests are slow from 360 s."""
    requests = [[float(i), 10, 5] for i in range(480)]
    with (tmp_path / "requests.jsonl").open("w") as file:
        for i, (at, prompt, output) in enumerate(requests):
            file.write(json.dumps({"episode": 0, "planned_s": at, "sent_s": at, "ttft_s": 9.0 if at >= 360 else 0.2,
                                   "prompt": prompt, "output": output, "error": "TimeoutError" if i < errors else None}) + "\n")
    with (tmp_path / "scrapes.jsonl").open("w") as file:
        for t in range(5, 481, 5):
            file.write(json.dumps({"episode": 0, "t": t + 0.01, "kv": min(1, max(0.2, 0.2 + (t - 300) / 75)), "running": 9, "waiting": 0}) + "\n")
    (tmp_path / "f1_grid_manifest.json").write_text(json.dumps(
        {"status": status, "replay": {"status": "complete"}, "settings": {"commit": "abc"}}))
    return [{"requests": requests}]


def test_score_reads_a_finished_run(tmp_path):
    result = j3.score(tmp_path, run_folder(tmp_path))
    mine = result["table"]["F4 v3"]
    assert (mine["cache_warned"], mine["cache_onsets"], mine["false_alarms"]) == (1, 1, 0) and 30 <= mine["median_lead_s"] <= 50
    assert result["verdict"] == "NO VERDICT" and result["auc_pooled"] > 0.95


@pytest.mark.parametrize("fault, message", [({"status": "INCOMPLETE"}, "nothing is scored"), ({"errors": 6}, "failed")])
def test_score_refuses_a_broken_run(tmp_path, fault, message):
    with pytest.raises(ValueError, match=message):
        j3.score(tmp_path, run_folder(tmp_path, **fault))


def test_the_committed_plan_is_what_the_document_says():
    episodes = j3.read_plan()
    kinds = [episode["kind"] for episode in episodes]
    assert kinds.count("breach") == j3.BREACHES and kinds.count("near miss") == j3.NEAR_MISSES
    for episode in episodes:
        assert all(0 <= at < episode["seconds"] and prompt >= 1 and output >= 1 and prompt + output <= 4097
                   for at, prompt, output in episode["requests"])
