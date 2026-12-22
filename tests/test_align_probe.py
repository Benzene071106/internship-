import asyncio
from dataclasses import replace
from pathlib import Path

import pytest

from enginesim import Engine
from scripts import align_probe as probe, probe_client as client

ROOT = Path(__file__).resolve().parents[1]


def samples(slowdown):
    return [(base + offset, 0.1 * (slowdown if offset % 4 else 1)) for base in probe.BASES for offset in probe.OFFSETS] * probe.REPEATS


@pytest.mark.parametrize(("slowdown", "verdict"), [(3, "CONFIRMED"), (1.5, "MIXED"), (1.05, "REFUTED")])
def test_verdicts(slowdown, verdict):
    assert probe.score(samples(slowdown))["verdict"] == verdict


def test_one_fast_length_is_enough_to_withhold_the_confirmation():
    assert probe.score([(n, 0.1 if n == 2050 else s) for n, s in samples(3)])["verdict"] == "MIXED"


def test_missing_samples_are_not_scored():
    with pytest.raises(ValueError, match="nothing is scored"):
        probe.score(samples(3)[1:])


def test_lengths_fit_the_server_and_are_interleaved():
    _, order = probe.schedule()
    assert max(order) + 1 <= 4096 and len(order) == 400 and order[:20] != sorted(order[:20])


def test_measures_a_server_with_and_without_the_effect(monkeypatch):
    monkeypatch.setattr(probe, "REPEATS", 3)
    monkeypatch.setattr(probe, "BASES", (3072, 4080))  # Long steps: a timer on Windows can be 16 ms late.

    async def run(engine):
        async with client.stand_in(engine, speed=4) as base:
            return probe.score(await probe.measure(base, "stand-in"))["slowdown"]
    assert min(asyncio.run(run(Engine())).values()) > 1.8
    assert max(asyncio.run(run(replace(Engine(), unaligned_token_s=0))).values()) < 1.5


def test_document_quotes_the_predictions(capsys):
    probe.main(["--plan"])
    assert capsys.readouterr().out in (ROOT / "docs/evidence/align_probe_prereg.md").read_text(encoding="utf-8")
