import asyncio
import hashlib
import json

import pytest

from bench import crosscheck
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
    metadata = argv[argv.index("--metadata") + 1:argv.index("--result-dir")]
    assert set(metadata) == {"corpus_count=2", "corpus_sha256=" + hashlib.sha256(corpus.read_bytes()).hexdigest()}
    with pytest.raises(ValueError, match="has 2 prompts; expected 3"):
        native_command("http://fixture", "model", 64, 2, corpus, 3, tmp_path, "arm-b")
    assert prompt_count(64, True) == 512 and prompt_count(384, False) == 2048

def test_corpus_retries_deterministically_and_is_bounded(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace

    batches = []

    class Dataset:
        def __init__(self, random_seed):
            self.seed = random_seed
            batches.append(random_seed)

        def sample(self, _tokenizer, count, **_):
            good = [SimpleNamespace(prompt=f"exact {self.seed}")]
            return good + [SimpleNamespace(prompt="short")] * (count - 1)

    tokenizer = lambda text: SimpleNamespace(input_ids=text.split())
    monkeypatch.setitem(sys.modules, "transformers", SimpleNamespace(
        AutoTokenizer=SimpleNamespace(from_pretrained=lambda *_args, **_kwargs: tokenizer)))
    monkeypatch.setitem(sys.modules, "vllm.benchmarks.datasets", SimpleNamespace(RandomDataset=Dataset))
    corpus = tmp_path / "corpus.jsonl"
    assert crosscheck.make_corpus(corpus, "test", (2, 64), 3) == ["exact 7", "exact 8", "exact 9"]
    assert batches == [7, 8, 9]
    prompts, metadata = crosscheck.read_corpus(corpus, 3)
    assert len(prompts) == metadata["corpus_count"] == 3
    assert metadata["corpus_sha256"] == hashlib.sha256(corpus.read_bytes()).hexdigest()
    with pytest.raises(RuntimeError, match=r"exhausted 8 batches: 8/9"):
        crosscheck.make_corpus(tmp_path / "unwritten.jsonl", "test", (2, 64), 9)
    assert not (tmp_path / "unwritten.jsonl").exists()


def test_full_corpus_can_produce_491_scored_samples_and_nonempty_reason():
    async def send(prompt):
        return None if prompt.startswith("failed-") else 0.1

    prompts = ["healthy"] * 491 + [f"failed-{i}" for i in range(21)]
    result = asyncio.run(measure(prompts, 64, send))
    assert result["completed"] == 491 and result["failed"] == 21
    assert result["valid"] == "False"
    assert result["invalid_reason"] == "21/512 scored requests had no usable TTFT"


def test_corpus_exhaustion_prevents_queue_from_starting_either_arm(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from b200 import night_queue

    manifest = SimpleNamespace(data={"jobs": {"crosscheck": {}}}, out=tmp_path, result_dir=lambda *_: None)
    queue = night_queue.Queue(manifest, None, True)

    def fail(*_):
        raise RuntimeError("exhausted")

    monkeypatch.setattr(night_queue, "make_corpus", fail)
    monkeypatch.setattr(queue, "run_step", lambda *_: pytest.fail("started before corpus was verified"))
    with pytest.raises(RuntimeError, match="exhausted"):
        queue.run_job("crosscheck")
