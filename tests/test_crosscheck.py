import asyncio
import hashlib
import json

import pytest

from bench.crosscheck import measure, native_command, prompt_count


def test_matched_client_excludes_readiness_and_warmup_from_p95():
    prompts = ["first", "second", "third"]
    replayed = []
    replies = iter([10.0, 20.0, 30.0, 0.1, 0.2, 0.3])

    async def send(prompt):
        replayed.append(prompt)
        return next(replies)

    result = asyncio.run(measure(prompts, 2, send))
    assert replayed == ["first"] * 3 + prompts
    assert result["completed"] == 3 and result["failed"] == 0
    assert result["ttft_p95_s_client"] == pytest.approx(0.29)
    assert result["ttfts_s"] == [0.1, 0.2, 0.3]


def test_native_uses_same_ordered_corpus_and_prelude(tmp_path):
    corpus = tmp_path / "corpus.jsonl"
    corpus.write_bytes(b'{"prompt":"alpha"}\n{"prompt":"beta"}\n')
    argv = native_command("http://fixture", "model", 64, 2, corpus, 2, tmp_path, "arm-b")
    option = lambda flag: argv[argv.index(flag) + 1]
    assert option("--dataset-name") == "custom" and option("--dataset-path") == str(corpus)
    assert option("--num-prompts") == option("--max-concurrency") == option("--num-warmups") == "2"
    assert option("--request-rate") == "inf"
    assert {"--skip-chat-template", "--disable-shuffle", "--no-oversample", "--save-detailed"} <= set(argv)
    assert json.loads(option("--extra-body")) == {"min_tokens": 64, "cache_salt": "arm-b"}
    assert option("--metadata") == "corpus_sha256=" + hashlib.sha256(corpus.read_bytes()).hexdigest()
    assert prompt_count(64, True) == 512 and prompt_count(384, False) == 2048
