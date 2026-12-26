import json
from collections import Counter

import pytest

from forecast import j3, round2, trouble


def test_the_episodes_are_new_and_as_planned():
    cases = round2.read()
    assert Counter(case.kind for case in cases) == round2.WANTED
    assert all(0 <= at < trouble.SECONDS and prompt + output <= 4096 for case in cases for at, prompt, output in case.rows)
    assert all((case.stall is not None) == (case.kind == "stall") for case in cases)
    assert all(sum(case.stall) < trouble.SECONDS - 30 for case in cases if case.stall)

    def pieces(rows):
        shapes = [tuple(row[1:]) for row in rows]
        return {tuple(shapes[i:i + 6]) for i in range(len(shapes) - 5) if len(set(shapes[i:i + 6])) > 3}
    old = set().union(*(pieces(episode["requests"]) for episode in j3.read_plan()))
    assert not any(pieces(case.rows) & old for case in cases if case.kind.startswith("public"))


def test_measured_files_give_the_same_answer_as_the_plan(tmp_path):
    cases = round2.read()
    worlds = {}
    for number, case in enumerate(cases):
        world = worlds[number] = trouble.with_stall(case.rows, case.stall, trouble.SECONDS)
        folder = tmp_path / trouble.FOLDER.format(number)
        folder.mkdir()
        (folder / "requests.jsonl").write_text("".join(json.dumps(
            {"episode": number, "sent_s": at, "ttft_s": ttft, "prompt": prompt, "output": output, "error": None}) + "\n"
            for (at, prompt, output), ttft in zip(case.rows, world.ttft.tolist())), encoding="utf-8")
        (folder / "scrapes.jsonl").write_text("".join(json.dumps(
            {"episode": number, "t": t, "kv": kv, "running": None, "waiting": None}) + "\n"
            for t, kv in zip(world.series.t.tolist(), world.series.kv.tolist())), encoding="utf-8")
    (tmp_path / "result.json").write_text('{"source": "REHEARSAL, not a GPU"}', encoding="utf-8")
    with pytest.raises(ValueError, match="rehearsal"):
        trouble.measured(tmp_path, cases)
    (tmp_path / "result.json").write_text('{"source": "vLLM"}', encoding="utf-8")
    assert round2.judge(cases, trouble.measured(tmp_path, cases)) == round2.judge(cases, worlds)
    assert round2.main(["--score", str(tmp_path)]) == 0


def test_an_episode_of_another_start_needs_resume(tmp_path):
    (tmp_path / "episode-00").mkdir()
    (tmp_path / "episode-00/times.json").write_text("{}", encoding="utf-8")
    with pytest.raises(SystemExit):
        round2.main(["--base", "http://127.0.0.1:1", "--pid", "1", "--out", str(tmp_path)])
