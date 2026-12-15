import asyncio

import aiohttp
from aiohttp import web
import pytest

from monitoring.incidents import Store, create_app


def alert(name, status="firing", *, topology="b200", start=1, **labels):
    return {
        "labels": {"alertname": name, "topology": topology, **labels},
        "status": status, "startsAt": f"2026-12-10T08:00:{start:02}Z",
        "endsAt": "2026-12-10T08:01:00Z" if status == "resolved" else "0001-01-01T00:00:00Z",
    }


def test_lifecycle_groups_components_and_preserves_receipts(tmp_path):
    path = tmp_path / "incidents.db"
    store = Store(path, grace_s=30)
    firing = {"alerts": [alert("GatewayTTFT", service="gateway", trace_id="fit-2"),
                         alert("VllmQueue", service="vllm"),
                         alert("GpuHot", service="gpu")]}
    store.ingest(firing, 100)
    store.ingest(firing, 105)
    assert list(store.export()) == [{"received_ts": t, "payload": firing} for t in (100, 105)]
    store.advance(1, "acknowledged", "operator", "Examining service metrics", 106)
    store.advance(1, "mitigated", "operator", "Load returned to baseline", 108)

    # Restart after partial resolution, then verify the persisted quiet window.
    store.ingest({"alerts": [alert("GatewayTTFT", "resolved", service="gateway", trace_id="fit-2")]}, 110)
    store = Store(path, grace_s=30)
    assert store.draft(1, 150)["state"] == "mitigated"
    store.ingest({"alerts": [alert("VllmQueue", "resolved", service="vllm"),
                             alert("GpuHot", "resolved", service="gpu")]}, 160)
    assert store.draft(1, 189)["state"] == "mitigated"
    draft = store.draft(1, 190)
    assert draft["state"] == "resolved"
    assert draft["cause"] is None and draft["human_review_required"]
    assert [e["event"] for e in draft["timeline"]] == [
        "opened", "alert_firing", "alert_firing", "alert_firing", "acknowledged", "mitigated",
        "alert_resolved", "alert_resolved", "alert_resolved", "resolved",
    ]
    assert draft["timeline"][1]["labels"]["trace_id"] == "fit-2"
    assert draft["timeline"][1]["receipt"] == 1


def test_late_duplicates_and_flapping(tmp_path):
    store = Store(tmp_path / "incidents.db", grace_s=30)
    store.ingest({"alerts": [alert("Old", "resolved")]}, 100)
    store.ingest({"alerts": [alert("Old"), alert("Other", topology="elsewhere"),
                             alert("Watchdog"), alert("Synthetic", probe="1")]}, 110)
    assert store.draft(1, 111)["topology"] == "elsewhere"
    store.ingest({"alerts": [alert("Slow")]}, 115)
    store.ingest({"alerts": [alert("Slow", "resolved")]}, 120)
    store.ingest({"alerts": [alert("Slow"), alert("Slow", start=2)]}, 140)
    assert store.draft(2, 170)["state"] == "open"
    store.ingest({"alerts": [alert("Slow", "resolved", start=2)]}, 175)
    assert store.draft(2, 205)["state"] == "resolved"
    store.ingest({"alerts": [alert("Slow")]}, 220)
    with pytest.raises(ValueError, match="unknown incident"):
        store.draft(3, 220)


def test_invalid_batch_cannot_partially_ingest(tmp_path):
    store = Store(tmp_path / "incidents.db")
    with pytest.raises(ValueError, match="ISO datetime"):
        store.ingest({"alerts": [alert("Valid"), {"labels": {"alertname": "Invalid"}, "status": "firing"}]}, 100)
    assert list(store.export()) == []
    with pytest.raises(ValueError, match="unknown incident"):
        store.draft(1, 101)


def test_alertmanager_webhook_to_persisted_draft(tmp_path):
    async def run():
        store = Store(tmp_path / "incidents.db")
        runner = web.AppRunner(create_app(store, clock=lambda: 100))
        await runner.setup()
        try:
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            url = f"http://127.0.0.1:{runner.addresses[0][1]}/alerts"
            async with aiohttp.ClientSession() as client:
                # Missing service, group and trace data are valid for aggregate alerts.
                entry = alert("Aggregate")
                del entry["labels"]["topology"]
                async with client.post(url, json={"alerts": [entry]}) as response:
                    assert response.status == 202
                    assert await response.json() == {"receipt_id": 1}
                async with client.post(url, json={"bad": []}) as response:
                    assert response.status == 400
            draft = store.draft(1, 100)
            assert draft["topology"] == "default"
            assert draft["timeline"][1]["labels"] == {"alertname": "Aggregate"}
            assert len(list(store.export())) == 1
        finally:
            await runner.cleanup()

    asyncio.run(run())
