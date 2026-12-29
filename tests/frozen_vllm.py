"""An ASGI stand-in for vLLM, served by uvicorn like the real one, so that freezing its process also freezes uvicorn's timer for idle connections."""
import asyncio
import json


async def app(scope, receive, send):
    if scope["type"] != "http":
        return
    raw = b""
    while True:
        part = await receive()
        raw += part.get("body", b"")
        if not part.get("more_body"):
            break
    body = json.loads(raw or b"{}")
    count, prompt = body.get("max_tokens", 1), len(body.get("prompt", "").split())
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/event-stream")]})

    async def event(text):
        await send({"type": "http.response.body", "body": b"data: " + text.encode() + b"\n\n", "more_body": True})
    for _ in range(count):
        await asyncio.sleep(0.015)
        await event(json.dumps({"choices": [{"index": 0, "text": "x"}]}))
    await event(json.dumps({"choices": [], "usage": {"prompt_tokens": prompt, "completion_tokens": count}}))
    await event("[DONE]")
    await send({"type": "http.response.body", "body": b""})
