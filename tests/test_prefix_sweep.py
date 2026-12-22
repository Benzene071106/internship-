import asyncio
from pathlib import Path

import pytest

from enginesim import quantile
from scripts import prefix_sweep as sweep, probe_client as client

ROOT = Path(__file__).resolve().parents[1]


def rows(factor=1.0, hit=0.0):
    return [(cell, [sweep.predict(cell)[1] * factor] * 3, cell[1] + hit) for cell in sweep.schedule()]


@pytest.mark.parametrize(("factor", "hit", "verdict"), [(1.1, 0, "PASS"), (1.5, 0, "FAIL"), (1.1, 0.1, "INVALID")])
def test_verdicts(factor, hit, verdict):
    assert sweep.score(rows(factor, hit))["verdict"] == verdict


def test_missing_cells_are_not_scored():
    with pytest.raises(ValueError, match="nothing is scored"):
        sweep.score(rows()[1:])


def test_prompts_fit_the_server():
    assert all(prompt + output <= 4096 and prompt * share % 16 == 0 for (prompt, output), share, _ in sweep.schedule())


def test_a_shared_beginning_is_found_and_makes_the_server_faster():
    seen = {}

    async def run():
        async with client.stand_in(speed=10) as base:
            cells = [((2048, 256), share, 2.5) for share in (0, 0.75)]
            await sweep.measure(base, "stand-in", lambda cell, ttft, hit: seen.update({cell[1]: (quantile(ttft, 0.5), hit)}),
                                speed=10, duration=20, cells=cells)
    asyncio.run(run())
    assert seen[0][1] == 0 and seen[0.75][1] == pytest.approx(0.75)
    assert seen[0.75][0] < seen[0][0] / 2


def test_document_quotes_the_predictions(capsys):
    sweep.main(["--plan"])
    assert capsys.readouterr().out in (ROOT / "docs/evidence/prefix_sweep_prereg.md").read_text(encoding="utf-8")
