import asyncio
from dataclasses import replace

import pytest

from enginesim import Engine
from scripts import model_sweep as sweep, probe_client as client

OTHER = replace(Engine(), step_s=0.012, token_s=27e-6, unaligned_token_s=30e-6, generate_s=0.006, generate_request_s=45e-6, context_s=30e-9)


def steps(engine):
    """What a perfect calibration would measure."""
    reads = {n + extra: engine.ingest_s + (n + extra) * engine.ingest_token_s + engine.step_time(n + extra, 0, 0)
             for n in sweep.READS for extra in (0, 1)}
    generates = {(count, prompt): engine.step_time(0, count, count * (prompt + sweep.GENERATE_OUTPUT // 2))
                 for count, prompt in sweep.GENERATES}
    return reads, generates


@pytest.mark.parametrize("engine", [Engine(), OTHER, replace(OTHER, unaligned_token_s=0.0)])
def test_fit_finds_the_step_times(engine):
    fitted = sweep.fit(*steps(engine), engine.kv_tokens)
    for name in ("step_s", "token_s", "unaligned_token_s", "generate_s", "generate_request_s", "context_s"):
        assert getattr(fitted, name) == pytest.approx(getattr(engine, name), rel=0.02, abs=1e-9), name


def test_calibration_that_shows_no_cost_per_token_is_refused():
    reads, generates = steps(Engine())
    with pytest.raises(ValueError, match="calibration failed"):
        sweep.fit(dict.fromkeys(reads, 0.1), generates, 443_536)


def test_calibration_measures_a_server(monkeypatch):
    monkeypatch.setattr(sweep, "READ_REPEATS", 3)
    monkeypatch.setattr(sweep, "GENERATE_REPEATS", 1)
    monkeypatch.setattr(sweep, "GENERATE_OUTPUT", 128)

    async def run():
        async with client.stand_in(OTHER) as base, client.session() as http:
            return await sweep.calibrate(http, base, "stand-in")
    fitted = sweep.fit(*asyncio.run(run()), 443_536)
    assert fitted.token_s == pytest.approx(OTHER.token_s, rel=0.3)
    assert fitted.unaligned_token_s == pytest.approx(OTHER.unaligned_token_s, rel=0.3)
    assert sweep.Engine.step_time(fitted, 0, 128, 200_000) == pytest.approx(OTHER.step_time(0, 128, 200_000), rel=0.4)


def test_schedule_follows_the_cache_and_refuses_what_does_not_fit():
    cells = sweep.schedule(443_536)
    assert len(cells) == 12 and (1024, 256, 520) in cells
    with pytest.raises(ValueError, match="does not fit"):
        sweep.schedule(2_000_000)


@pytest.mark.parametrize(("factor", "verdict"), [(1.1, "PASS"), (1.5, "FAIL")])
def test_verdicts(factor, verdict):
    predictions = [{"cell": cell, "p95_s": 2.0, "uncalibrated_p95_s": 4.0} for cell in sweep.schedule(443_536)]
    measured = [(cell, [2.0 * factor]) for cell in sweep.schedule(443_536)]
    assert sweep.score(predictions, measured)["verdict"] == verdict
    with pytest.raises(ValueError, match="nothing is scored"):
        sweep.score(predictions, measured[1:])


@pytest.mark.parametrize(("size", "message"), [("100,000", "too small"), ("2,000,000", "does not fit")])
def test_an_unfit_cache_is_refused_before_any_request(tmp_path, capsys, size, message):
    log = tmp_path / "vllm.log"
    log.write_text(f"GPU KV cache size: {size} tokens\n")
    with pytest.raises(SystemExit):
        sweep.main(["--base", "http://127.0.0.1:9", "--model", "a/b", "--vllm-log", str(log), "--out", str(tmp_path / "out")])
    assert message in capsys.readouterr().err
