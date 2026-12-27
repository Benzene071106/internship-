from hashlib import sha1, sha256
import importlib.util
import json
from pathlib import Path
import shutil

import pytest

SPEC = importlib.util.spec_from_file_location("verify_model", Path(__file__).resolve().parents[1] / "security/verify_model.py")
verify = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verify)
WEIGHTS, CONFIG = b"weights" * 1000, b'{"model_type": "x"}'


def cache(root, files=None, revision="a" * 40):
    """The layout of the Hugging Face cache: snapshots/<commit>/<name> is a link to blobs/<hash>."""
    folder = root / "models--org--name"
    snapshot = folder / "snapshots" / revision
    snapshot.mkdir(parents=True)
    (folder / "blobs").mkdir()
    for name, content in (files or {"model.safetensors": WEIGHTS, "config.json": CONFIG}).items():
        large = name.endswith((".safetensors", ".bin"))
        blob = sha256(content).hexdigest() if large else sha1(b"blob %d\0" % len(content) + content).hexdigest()
        (folder / "blobs" / blob).write_bytes(content)
        try:
            (snapshot / name).symlink_to(Path("../../blobs") / blob)
        except OSError:
            pytest.skip("this system does not allow symbolic links")
    return snapshot


def blob_of(snapshot, name):
    return (snapshot / name).resolve()


def run(capsys, *arguments):
    code = verify.main([str(item) for item in arguments])
    return code, capsys.readouterr().out


def test_an_intact_model_passes_and_can_be_recorded(tmp_path, capsys):
    snapshot, lock = cache(tmp_path), tmp_path / "model.json"
    assert run(capsys, snapshot, "--record", lock)[0] == 0
    saved = json.loads(lock.read_text(encoding="utf-8"))
    assert saved["revision"] == "a" * 40 and saved["files"]["model.safetensors"] == sha256(WEIGHTS).hexdigest()
    assert run(capsys, snapshot, "--check", lock) == (0, "PASS 2 files\n")


def test_changed_weights_fail_even_without_a_record(tmp_path, capsys):
    snapshot = cache(tmp_path)
    blob_of(snapshot, "model.safetensors").write_bytes(WEIGHTS[:-1] + b"X")
    code, out = run(capsys, snapshot)
    assert code == 1 and "model.safetensors: content does not match" in out


def test_a_consistently_replaced_file_fails_against_the_record(tmp_path, capsys):
    lock = tmp_path / "model.json"
    assert run(capsys, cache(tmp_path / "one"), "--record", lock)[0] == 0
    other = cache(tmp_path / "two", {"model.safetensors": b"other", "config.json": CONFIG, "extra.json": b"{}"})
    code, out = run(capsys, other, "--check", lock)
    assert code == 1 and "model.safetensors: differs from the record" in out and "extra.json: not in the record" in out
    shutil.rmtree(tmp_path / "two")
    code, out = run(capsys, cache(tmp_path / "two", {"model.safetensors": WEIGHTS}, "b" * 40), "--check", lock)
    assert code == 1 and "config.json: missing" in out and "revision" in out


@pytest.mark.parametrize("name", ["pytorch_model.bin", "modeling.py", "scheduler.pkl"])
def test_files_that_can_run_code_fail(tmp_path, capsys, name):
    code, out = run(capsys, cache(tmp_path, {"model.safetensors": WEIGHTS, name: b"x"}))
    assert code == 1 and f"{name}: can run code" in out


def test_an_empty_or_unlinked_folder_fails(tmp_path, capsys):
    (tmp_path / "empty").mkdir()
    assert run(capsys, tmp_path / "empty")[0] == 1
    snapshot = cache(tmp_path)
    (snapshot / "plain.json").write_bytes(b"{}")
    code, out = run(capsys, snapshot)
    assert code == 1 and "plain.json: not a link into the cache" in out


def published(files, revision="a" * 40):
    """The answer of Hugging Face: a Git blob id for each file, and a SHA-256 for the large ones."""
    entries = []
    for name, content in files.items():
        entry = {"rfilename": name, "blobId": sha1(b"blob %d\0" % len(content) + content).hexdigest()}
        if name.endswith(".safetensors"):
            entry = {"rfilename": name, "blobId": "0" * 40, "lfs": {"sha256": sha256(content).hexdigest()}}
        entries.append(entry)
    return {"sha": revision, "siblings": entries}


@pytest.mark.parametrize("theirs, message", [
    ({"model.safetensors": WEIGHTS, "config.json": CONFIG}, None),
    ({"model.safetensors": WEIGHTS, "config.json": CONFIG, "README.md": b"docs"}, None),  # vLLM does not download it.
    ({"model.safetensors": WEIGHTS, "config.json": CONFIG, "two.safetensors": b"2"}, "two.safetensors: published, but not here"),
    ({"model.safetensors": b"official", "config.json": CONFIG}, "model.safetensors: differs from the published file"),
    ({"model.safetensors": WEIGHTS, "config.json": b"official"}, "config.json: differs from the published file"),
    ({"model.safetensors": WEIGHTS}, "config.json: not among the published files"),
])
def test_hub_compares_with_the_published_hashes(tmp_path, capsys, monkeypatch, theirs, message):
    asked = []
    monkeypatch.setattr(verify, "ask_hub", lambda model, revision: asked.append((model, revision)) or published(theirs))
    code, out = run(capsys, cache(tmp_path), "--hub")
    assert asked == [("org/name", "a" * 40)]
    assert (code, message is None or message in out) == (0 if message is None else 1, True)


def test_hub_fails_when_it_gets_no_hash_or_another_commit(tmp_path, capsys, monkeypatch):
    bare = {"sha": "b" * 40, "siblings": [{"rfilename": "model.safetensors"}, {"rfilename": "config.json"}]}
    monkeypatch.setattr(verify, "ask_hub", lambda *_: bare)
    code, out = run(capsys, cache(tmp_path), "--hub")
    assert code == 1 and "config.json: differs" in out and "commit" in out
