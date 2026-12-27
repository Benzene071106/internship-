import asyncio

from aiohttp import ClientSession

from incidents.notify import IncidentBook, FileChannel, Notifier, create_app
from stress.mock_vllm import serve


def test_lifecycle_api_and_metrics(tmp_path):
    async def scenario():
        now = [100.0]
        book = IncidentBook(clock=lambda: now[0], escalate_after_s=5, postmortems=tmp_path)
        alert = {"labels": {"alertname": "Example", "group": "tenant", "severity": "page"}, "fingerprint": "sample"}
        _, item = book.ingest({"alerts": [alert]})[0]
        now[0] = 105
        assert [name for name, _ in book.escalate_due()] == ["escalated"]
        assert book.escalate_due() == []
        async with serve(create_app(Notifier([FileChannel(tmp_path / "notify.jsonl")], book))) as url:
            async with ClientSession() as client:
                for action in ("ack", "assign", "resolve", "resolve"):
                    async with client.post(f"{url}/incidents/{item.id}/{action}",
                                           json={"who": "operator", "note": "Recovery observed"}) as response:
                        assert response.status == 200
                        await response.read()
                async with client.get(url + "/metrics") as response:
                    metrics = await response.text()
        assert [entry["event"] for entry in item.timeline] == ["opened", "escalated", "acked", "assigned", "resolved"]
        assert book.ingest({"alerts": [alert]}) == []
        assert "incident_mtta_seconds_count 1.0" in metrics
        assert "incident_mttr_seconds_count 1.0" in metrics
        assert "incidents_open 0.0" in metrics
        assert "Recovery observed" in (tmp_path / f"{item.id}.md").read_text(encoding="utf-8")
    asyncio.run(scenario())
