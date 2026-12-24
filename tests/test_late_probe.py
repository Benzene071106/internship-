import asyncio
import json
from pathlib import Path

import pytest

from gateway.late import SECONDS_PER_TOKEN
from scripts import late_probe as probe

ROOT = Path(__file__).resolve().parents[1]


def test_document_quotes_the_predictions(capsys):
    probe.main(["--plan"])
    assert capsys.readouterr().out in (ROOT / "docs/evidence/late_probe_prereg.md").read_text(encoding="utf-8")


def test_both_arms_send_every_burst_and_prompts_fit():
    plan = probe.schedule()
    assert len(set(plan)) == len(plan) == len(probe.KINDS) * len(probe.SEEDS) * 2
    assert abs(sum(arm == "observe" for _, _, arm in plan[::2]) - len(plan) / 4) < 1
    # Even at three characters per token instead of four, prompt and answer fit in 4,096 tokens.
    assert all(prompt * 4 / 3 + output <= 4096 for kind in probe.KINDS for _, prompt, output, _ in probe.trial(kind, 1))
    assert len(probe.TEXT) > 400_000


def simulated(plan):
    """The logs that the simulated server and the Gateway's rule would leave."""
    logs = {arm: [] for arm in probe.ARMS}
    for kind, seed, arm in plan:
        rows = probe.trial(kind, seed)
        ttft, _ = probe.replay(rows)
        waits = probe.burst.unread(*(probe.np.array(c, float) for c in ([r[0] for r in rows], ttft, [r[1] for r in rows])))
        for (at, prompt, *_), first, wait in zip(rows, ttft, waits * SECONDS_PER_TOKEN):
            refused = arm == "refuse" and wait > 3
            logs[arm].append({"group": f"{kind}|{seed}", "ts_start": at, "ttft_s": None if refused else first if arm == "observe" else min(first, 2.9),
                              "e2e_s": 9.0, "expected_wait_s": wait, "status": "error" if refused else "ok", "prompt_tokens": prompt,
                              **({"refused_late": True} if refused else {})})
        logs[arm].append({"group": f"check|{kind}|{seed}", "expected_wait_s": probe.CHECK * SECONDS_PER_TOKEN})
    return logs


def test_verdicts():
    plan = probe.schedule(seeds=(1, 2))
    good = probe.score(simulated(plan), plan)
    assert (good["warning"], good["refusing"]) == ("PASS", "PASS") and good["estimated_to_real_prompt_tokens"] == 1

    def changed(change):
        logs = simulated(plan)
        logs = {arm: [{**row, **change(arm, row)} for row in rows] for arm, rows in logs.items()}
        result = probe.score(logs, plan)
        return result["warning"], result["refusing"]
    assert changed(lambda arm, row: {"expected_wait_s": 1.0} if row["group"].startswith("check|small") else {})[0] == "FAIL"
    assert changed(lambda arm, row: {"expected_wait_s": 0.0}) == ("FAIL", "PASS")
    assert changed(lambda arm, row: {"refused_late": True, "ttft_s": None} if arm == "refuse" and "small burst|" in row["group"] else {})[1] == "FAIL"
    assert changed(lambda arm, row: {"ttft_s": 5.0} if arm == "refuse" and "ttft_s" in row else {})[1] == "FAIL"
    assert changed(lambda arm, row: {"status": "error"} if arm == "observe" else {}) == ("INVALID", "INVALID")
    few = [entry for entry in plan if entry[0] == "small burst"]
    assert probe.score(simulated(few), few)["warning"] == "NO VERDICT"
    logs = simulated(plan)
    logs["observe"].pop(0)
    with pytest.raises(ValueError, match="missing"):
        probe.score(logs, plan)


def test_a_small_measurement_through_two_real_gateways(tmp_path, monkeypatch):
    monkeypatch.setattr(probe, "SECONDS", 3)
    monkeypatch.setattr(probe, "BURST_AT", 0.5)
    plan = [("small burst", 1, "observe"), ("small burst", 1, "refuse")]
    (tmp_path / "plan.json").write_text(json.dumps(plan))

    async def run():
        async with probe.client.stand_in(probe.SERVER) as base:
            await probe.measure(base, "stand-in", tmp_path, plan, probe.client.tokens)
    asyncio.run(run())
    with pytest.raises(ValueError, match="not complete"):
        probe.read(tmp_path)
    (tmp_path / "result.json").write_text("{}")
    result = probe.read(tmp_path)
    assert result["failed"] == 0 and result["count_not_given_back"] == [] and result["requests"] == 2 * len(probe.trial("small burst", 1))
