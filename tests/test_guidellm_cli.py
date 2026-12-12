import asyncio
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
from time import time

from aiohttp import web
import pytest

from bench import guidellm_crosscheck as guide


TOKENIZER = """
import sys
from tokenizers import Tokenizer
from tokenizers.models import WordLevel
from tokenizers.pre_tokenizers import Whitespace
from transformers import PreTrainedTokenizerFast

raw = Tokenizer(WordLevel({"[UNK]": 0, "salt": 1, "fixture": 2, "token": 3}, unk_token="[UNK]"))
raw.pre_tokenizer = Whitespace()
PreTrainedTokenizerFast(tokenizer_object=raw, unk_token="[UNK]").save_pretrained(sys.argv[1])
"""


def test_pinned_guidellm_cli_sends_salt_on_every_scored_request(tmp_path, monkeypatch):
    configured = os.environ.get("OPS_TEST_GUIDELLM_BIN")
    if not configured:
        pytest.skip("set OPS_TEST_GUIDELLM_BIN to the separate GuideLLM venv bin directory")
    binaries = Path(configured).resolve()
    executable = binaries / "guidellm"
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("GUIDELLM__") and key not in {"PYTHONPATH", "PYTHONHOME"}}
    env.update(HF_HOME=str(tmp_path / "hf-cache"), HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", CUDA_VISIBLE_DEVICES="",
               NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost", TOKENIZERS_PARALLELISM="false")
    version = subprocess.check_output([str(executable), "--version"], env=env, cwd=tmp_path,
                                      text=True, timeout=30)
    assert version.strip().endswith(f"version: {guide.VERSION}")
    monkeypatch.setattr(guide, "venv_bin", lambda: binaries)

    model = str(tmp_path / "tokenizer")
    subprocess.run([str(binaries / "python"), "-c", TOKENIZER, model], env=env, cwd=tmp_path,
                   check=True, timeout=60)
    shape = (256, 64)
    count = 512
    prompts = {f"salt fixture {index} " + " ".join(["token"] * 253) for index in range(count)}
    source = tmp_path / "original.jsonl"
    source.write_text("".join(json.dumps({"prompt": prompt}) + "\n" for prompt in sorted(prompts)),
                      encoding="utf-8")
    guide.build_corpus(source, tmp_path / "corpus.json", shape, count)
    salt = "guidellm-check-p256_o64-c64-guidellm:wire-regression"
    received = []

    async def health(_):
        return web.Response()

    async def models(_):
        return web.json_response({"object": "list", "data": [{"id": model, "object": "model"}]})

    async def complete(request):
        body = await request.json()
        received.append({**body, "path": request.path})
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        output_count = min(body.get("max_tokens") or 1, shape[1])
        metadata = {"id": "cmpl-fixture", "object": "text_completion", "created": int(time()), "model": model}
        events = [
            dict(metadata, choices=[{"text": "token", "index": 0, "finish_reason": None}]),
            dict(metadata, choices=[{"text": "", "index": 0, "finish_reason": "length"}]),
            dict(metadata, choices=[], usage={"prompt_tokens": shape[0], "completion_tokens": output_count,
                                              "total_tokens": shape[0] + output_count}),
        ]
        for event in events:
            await response.write(f"data: {json.dumps(event)}\n\n".encode())
        await response.write(b"data: [DONE]\n\n")
        return response

    async def run():
        app = web.Application()
        app.router.add_get("/v1/models", models)
        app.router.add_get("/health", health)
        app.router.add_post("/v1/completions", complete)
        runner = web.AppRunner(app)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", 0).start()
            port = runner.addresses[0][1]
            argv = guide.command(f"http://127.0.0.1:{port}", model, shape[1], 64, count, tmp_path, True, salt)
            child = await asyncio.create_subprocess_exec(
                *argv, cwd=tmp_path, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            try:
                log, _ = await asyncio.wait_for(child.communicate(), timeout=90)
            finally:
                if child.returncode is None:
                    child.kill()
                    await child.wait()
            assert child.returncode == 0, log.decode(errors="replace")
        finally:
            await runner.cleanup()

    asyncio.run(run())
    (tmp_path / "received_requests.jsonl").write_text(
        "".join(json.dumps(body) + "\n" for body in received), encoding="utf-8")
    scored = [body for body in received if body.get("prompt") in prompts]
    report = guide.parse_report(tmp_path / "guidellm.json")
    assert report["completed"] == count and report["failed"] == 0
    assert Counter(body["prompt"] for body in scored) == Counter(prompts)
    assert Counter(body.get("cache_salt") for body in scored) == {salt: count}
    assert all(body.get("stream") is True and body.get("max_tokens") == shape[1] and
               body.get("min_tokens") == shape[1] for body in scored)
    print(json.dumps({"scored_requests": len(scored), "other_completion_requests": len(received) - len(scored),
                      "scored_cache_salts": dict(Counter(body.get("cache_salt") for body in scored)),
                      "guide_completed": report["completed"], "guide_failed": report["failed"]}))
