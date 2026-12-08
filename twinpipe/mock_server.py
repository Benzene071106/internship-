"""A small stand-in for vLLM, for testing the pipeline without a GPU.

It is NOT vLLM. It imitates the parts the pipeline depends on:

* an OpenAI-compatible ``/v1/completions`` endpoint with SSE streaming,
* continuous batching with a slot limit (``max_num_seqs``),
* a KV-cache budget in tokens, with recompute-style preemption when it runs out,
* per-step decode time that grows with batch size, and prefill time that grows
  with prompt length,
* a Prometheus ``/metrics`` endpoint using vLLM's metric names.

The numbers are made up; only the *shape* of the behaviour is realistic
(flat latency at low load, a knee, then a steep rise).
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse


@dataclass
class EngineConfig:
    model: str = "mock-llm"
    max_num_seqs: int = 32
    kv_capacity_tokens: int = 40_000
    decode_step_base_s: float = 0.012
    decode_step_per_seq_s: float = 0.0004
    prefill_per_token_s: float = 0.00004
    prefill_base_s: float = 0.004


@dataclass
class _Seq:
    rid: str
    prompt_tokens: int
    max_tokens: int
    queue: asyncio.Queue
    generated: int = 0
    cancelled: bool = False
    arrival: float = field(default_factory=time.monotonic)

    @property
    def kv_tokens(self) -> int:
        return self.prompt_tokens + self.generated


class MockEngine:
    def __init__(self, cfg: EngineConfig):
        self.cfg = cfg
        self.waiting: list[_Seq] = []
        self.running: list[_Seq] = []
        self.preemptions = 0
        self.finished = 0
        self._wake = asyncio.Event()
        self._task: Optional[asyncio.Task] = None

    # ---- public ---------------------------------------------------------- #
    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    def submit(self, prompt_tokens: int, max_tokens: int) -> _Seq:
        seq = _Seq(uuid.uuid4().hex[:12], prompt_tokens, max_tokens, asyncio.Queue())
        self.waiting.append(seq)
        self._wake.set()
        return seq

    def kv_used(self) -> int:
        return sum(s.kv_tokens for s in self.running)

    def metrics_text(self) -> str:
        m = self.cfg.model
        kv = self.kv_used() / self.cfg.kv_capacity_tokens
        lines = [
            "# TYPE vllm:num_requests_running gauge",
            f'vllm:num_requests_running{{model_name="{m}"}} {len(self.running)}',
            "# TYPE vllm:num_requests_waiting gauge",
            f'vllm:num_requests_waiting{{model_name="{m}"}} {len(self.waiting)}',
            "# TYPE vllm:kv_cache_usage_perc gauge",
            f'vllm:kv_cache_usage_perc{{model_name="{m}"}} {kv:.4f}',
            "# TYPE vllm:num_preemptions_total counter",
            f'vllm:num_preemptions_total{{model_name="{m}"}} {self.preemptions}',
            "# TYPE vllm:request_success_total counter",
            f'vllm:request_success_total{{model_name="{m}"}} {self.finished}',
        ]
        return "\n".join(lines) + "\n"

    # ---- engine loop ------------------------------------------------------ #
    async def _loop(self) -> None:
        cfg = self.cfg
        while True:
            self._drop_cancelled()
            if not self.running and not self.waiting:
                self._wake.clear()
                await self._wake.wait()
                continue

            # 1) Admit waiting sequences while slots and KV budget allow.
            admitted: list[_Seq] = []
            while self.waiting and len(self.running) < cfg.max_num_seqs:
                cand = self.waiting[0]
                if self.kv_used() + cand.kv_tokens + 1 > cfg.kv_capacity_tokens and self.running:
                    break
                self.waiting.pop(0)
                self.running.append(cand)
                admitted.append(cand)

            # 2) Prefill the newly admitted batch (blocks decode, like non-chunked prefill).
            if admitted:
                tokens = sum(s.kv_tokens for s in admitted)
                await asyncio.sleep(cfg.prefill_base_s + tokens * cfg.prefill_per_token_s)
                for s in admitted:
                    if s.generated == 0 and not s.cancelled:
                        s.generated = 1
                        s.queue.put_nowait(1)
                        if s.generated >= s.max_tokens:
                            self._finish(s)

            if not self.running:
                continue

            # 3) One decode step for every running sequence.
            step = cfg.decode_step_base_s + cfg.decode_step_per_seq_s * len(self.running)
            await asyncio.sleep(step)

            # 4) Preempt (recompute) the newest sequences if the KV budget overflows.
            while self.running and self.kv_used() + len(self.running) > cfg.kv_capacity_tokens:
                victim = self.running.pop()
                self.waiting.insert(0, victim)
                self.preemptions += 1

            for s in list(self.running):
                if s.cancelled:
                    continue
                s.generated += 1
                s.queue.put_nowait(1)
                if s.generated >= s.max_tokens:
                    self._finish(s)

    def _finish(self, s: _Seq) -> None:
        if s in self.running:
            self.running.remove(s)
        self.finished += 1
        s.queue.put_nowait(None)

    def _drop_cancelled(self) -> None:
        self.running = [s for s in self.running if not s.cancelled]
        self.waiting = [s for s in self.waiting if not s.cancelled]


def _count_prompt_tokens(prompt: str) -> int:
    # Rough stand-in for a tokenizer: one token per whitespace-separated word.
    return max(1, len(prompt.split()))


def create_app(cfg: Optional[EngineConfig] = None) -> FastAPI:
    from contextlib import asynccontextmanager

    cfg = cfg or EngineConfig()
    state: dict[str, MockEngine] = {}

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        state["engine"] = MockEngine(cfg)
        state["engine"].start()
        yield

    app = FastAPI(title="twinpipe mock vLLM", lifespan=lifespan)

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

    @app.get("/v1/models")
    async def models() -> dict:
        return {"object": "list", "data": [{"id": cfg.model, "object": "model"}]}

    @app.get("/metrics")
    async def metrics() -> PlainTextResponse:
        return PlainTextResponse(state["engine"].metrics_text())

    @app.post("/v1/completions")
    async def completions(req: Request):
        body = await req.json()
        prompt = body.get("prompt", "")
        if isinstance(prompt, list):
            prompt = " ".join(map(str, prompt))
        max_tokens = int(body.get("max_tokens", 16))
        if max_tokens < 1:
            return JSONResponse({"error": "max_tokens must be >= 1"}, status_code=400)
        ptoks = _count_prompt_tokens(prompt)
        if not body.get("stream", False):
            return JSONResponse({"error": "mock server only supports stream=true"}, status_code=400)
        include_usage = bool((body.get("stream_options") or {}).get("include_usage"))
        engine = state["engine"]
        seq = engine.submit(ptoks, max_tokens)
        created = int(time.time())

        async def gen():
            sent = 0
            try:
                while True:
                    item = await seq.queue.get()
                    if item is None:
                        break
                    sent += 1
                    chunk = {
                        "id": f"cmpl-{seq.rid}",
                        "object": "text_completion",
                        "created": created,
                        "model": cfg.model,
                        "choices": [{"index": 0, "text": " tok", "finish_reason": None}],
                    }
                    yield f"data: {json.dumps(chunk)}\n\n"
                final = {
                    "id": f"cmpl-{seq.rid}",
                    "object": "text_completion",
                    "created": created,
                    "model": cfg.model,
                    "choices": [{"index": 0, "text": "", "finish_reason": "length"}],
                }
                yield f"data: {json.dumps(final)}\n\n"
                if include_usage:
                    usage = {
                        "id": f"cmpl-{seq.rid}",
                        "object": "text_completion",
                        "created": created,
                        "model": cfg.model,
                        "choices": [],
                        "usage": {
                            "prompt_tokens": ptoks,
                            "completion_tokens": sent,
                            "total_tokens": ptoks + sent,
                        },
                    }
                    yield f"data: {json.dumps(usage)}\n\n"
                yield "data: [DONE]\n\n"
            finally:
                seq.cancelled = True  # no-op if already finished

        return StreamingResponse(gen(), media_type="text/event-stream")

    return app


def run(host: str = "127.0.0.1", port: int = 8000, **overrides) -> None:
    import uvicorn

    cfg = EngineConfig(**{k: v for k, v in overrides.items() if v is not None})
    uvicorn.run(create_app(cfg), host=host, port=port, log_level="warning")
