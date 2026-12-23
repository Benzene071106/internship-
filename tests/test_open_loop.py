import asyncio
from collections import Counter
import csv
import json

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest

from b200 import f1_clean_sweep as job, loadtest
from b200.loadtest import poisson_schedule
from scripts import open_loop_score as scorer

TOKENS = 443_536

@pytest.fixture(autouse=True)
def alone_on_the_gpu(monkeypatch):
    """That check has its own tests in test_dgx_faults.py."""
    monkeypatch.setattr(scorer, "require_alone", lambda _: None)



def test_schedule_has_the_preregistered_cells_and_rates(tmp_path):
    cells = job.schedule(TOKENS, "G")
    assert len(cells) == len({cell.key for cell in cells}) == 30
    assert Counter(cell.shape for cell in cells) == dict.fromkeys(job.OPEN_LOOP, 5)
    assert max(cell.rate for cell in cells if cell.shape == (1024, 256)) == 5.71  # Quoted in the document.
    assert max(cell.rate for cell in cells if cell.shape == (512, 128)) == 11.43
    server = {"base": "http://x", "pid": 1, "log": "log"}
    command = job.command_for(cells[0], server, tmp_path / "point.csv")
    assert command[command.index("--rate") + 1] == str(cells[0].rate)
    assert "--rate" not in job.command_for(job.schedule(TOKENS, "F")[0], server, tmp_path / "point.csv")


def test_every_cell_gets_enough_requests_to_count():
    counts = [sum(1 for _ in poisson_schedule(cell.rate, job.MEASUREMENT, cell.seed)) for cell in job.schedule(TOKENS, "G")]
    assert min(counts) == 160 and job.MIN_OPEN_LOOP_REQUESTS <= min(counts) < job.MIN_P95_REQUESTS


def test_other_tiers_keep_their_keys():
    assert all("-c" in cell.key and "rate" not in cell.key for tier in "ACDEF" for cell in job.schedule(TOKENS, tier))


def test_predictions_match_the_preregistration():
    predict = scorer.predictor()
    text = (scorer.audit.ROOT / "docs/evidence/open_loop_prereg.md").read_text(encoding="utf-8")
    for shape in job.OPEN_LOOP:
        if shape not in scorer.SEALED:
            cells = sorted((cell for cell in job.schedule(TOKENS, "G") if cell.shape == shape), key=lambda cell: cell.rate)
            row = " | ".join(f"{predict(shape, cell.rate, cell.capacity)[1]:.2f}" for cell in cells)
            assert f"| {shape} | {row} |" in text


def test_scores_the_twenty_cells_and_never_opens_the_sealed_ones(tmp_path):
    cells = {}
    for cell in job.schedule(TOKENS, "G"):
        point = tmp_path / "cells" / cell.key / "point.csv"
        point.parent.mkdir(parents=True)
        if cell.shape not in scorer.SEALED:  # A missing file would fail the scorer if it looked.
            with point.open("w", encoding="utf-8", newline="") as file:
                writer = csv.DictWriter(file, ["kv_capacity_seqs", "ttft_p95_s_client"])
                writer.writeheader()
                writer.writerow({"kv_capacity_seqs": cell.capacity, "ttft_p95_s_client": 2.0})
        cells[cell.key] = {"status": "complete", "point": str(point.relative_to(tmp_path))}
    manifest = {"status": "COMPLETE", "settings": {"tier": "G"}, "kv_cache_tokens": TOKENS, "cells": cells}
    (tmp_path / "f1_grid_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    rows = scorer.load(tmp_path)
    assert len(rows) == 20
    assert scorer.score(rows, lambda *_: (10, 2.5))["verdict"] == "PASS"
    failed = scorer.score(rows, lambda *_: (10, 2.7))
    assert failed["verdict"] == "FAIL" and failed["under_predicted"] == 0 and failed["median_ratio_by_fraction"]["0.9"] == 1.35
    manifest["status"] = "INCOMPLETE"
    (tmp_path / "f1_grid_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="nothing is scored"):
        scorer.load(tmp_path)


def test_conversion_uses_the_first_level_that_reached_the_rate():
    points = [scorer.audit.Point("s", c, 1, 10, 100.0, 1.0, tput) for c, tput in ((16, 100), (32, 80), (64, 200))]
    assert scorer.in_flight(points, 5) == 8 and scorer.in_flight(points, 10) == 16 and scorer.in_flight(points, 15) == 40
    with pytest.raises(ValueError, match="above the closed-loop maximum"):
        scorer.in_flight(points, 21)


def test_an_arrival_sent_just_after_the_window_still_counts(monkeypatch, tmp_path):
    async def completions(request):
        response = web.StreamResponse()
        await response.prepare(request)
        await response.write(b'data: {"choices": [{"text": "x"}], "usage": {"completion_tokens": 1}}\n\ndata: [DONE]\n\n')
        return response

    async def metrics(_):
        return web.Response(text="vllm:num_requests_running 0\nvllm:num_requests_waiting 0\n")

    async def run():
        app = web.Application()
        app.add_routes([web.post("/v1/completions", completions), web.get("/metrics", metrics)])
        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            base = str(server.make_url("")).rstrip("/")
            args = loadtest.parse_args(["--model", "m", "--rate", "5", "--duration", "0.3", "--warmup", "0.1", "--stream",
                                        "--base", base, "--out", str(tmp_path / "point.csv")])
            sampler = loadtest.Sampler(session, base, 0)
            return await loadtest.run_level(session, base, "m", [[1, 2]], args, 1, sampler, 1, 9)

    # The last arrival is due one microsecond before the end, so it is always sent late.
    monkeypatch.setattr(loadtest, "poisson_schedule", lambda rate, duration, seed: iter([(0.0, 1), (duration - 1e-6, 2)]))
    point = asyncio.run(run())
    assert point["completed"] == 2 and "incomplete arrival schedule" not in point["invalid_reason"]
