"""Check downloaded model weights before serving them. Reads files only; needs no GPU or packages, and network only for --hub.

Usage: python security/verify_model.py ~/.cache/huggingface/hub/models--ORG--NAME/snapshots/COMMIT [--hub] [--record FILE | --check FILE]
The Hugging Face cache names each file after its hash, so damage shows without any record. --record saves the commit and
the SHA-256 of every file. --check also finds a file that was replaced together with its name. --hub finds that
without a record: it compares every file with the hashes that Hugging Face publishes for the same commit.
"""
import argparse
from hashlib import sha1, sha256
import json
from pathlib import Path
import sys
from urllib.request import urlopen

RUNS_CODE = {".bin", ".ckpt", ".pickle", ".pkl", ".pt", ".pth", ".py"}  # Pickle formats and trust_remote_code.


def hashes(path):
    """SHA-256, and the Git blob hash that the cache uses for small files."""
    plain, git = sha256(), sha1(b"blob %d\0" % path.stat().st_size, usedforsecurity=False)
    with path.open("rb") as stream:
        while block := stream.read(1 << 22):
            plain.update(block)
            git.update(block)
    return plain.hexdigest(), git.hexdigest()


def inspect(snapshot):
    files, blobs, problems = {}, {}, []
    for path in sorted(item for item in snapshot.rglob("*") if item.is_file()):
        name = path.relative_to(snapshot).as_posix()
        plain, git = hashes(path)
        files[name], blobs[name] = plain, git
        if path.suffix.lower() in RUNS_CODE:
            problems.append(f"{name}: can run code when it is loaded")
        if not path.is_symlink():
            problems.append(f"{name}: not a link into the cache, so it has no hash to compare")
        elif path.resolve().name not in (plain, git):
            problems.append(f"{name}: content does not match its hash")
    if not files:
        problems.append(f"no files in {snapshot}")
    return files, blobs, problems


def ask_hub(model, revision):
    with urlopen(f"https://huggingface.co/api/models/{model}/revision/{revision}?blobs=true", timeout=60) as reply:
        return json.load(reply)


def compare_hub(found, blobs, published):
    problems = [] if published.get("sha") == found["revision"] else [f"Hugging Face answered for commit {published.get('sha')}"]
    theirs = {item["rfilename"]: item for item in published["siblings"]}
    for name, plain in found["files"].items():
        if name not in theirs:
            problems.append(f"{name}: not among the published files")
        elif (theirs[name]["lfs"]["sha256"] != plain if theirs[name].get("lfs") else theirs[name].get("blobId") != blobs[name]):
            problems.append(f"{name}: differs from the published file")
    return problems + [f"{name}: published, but not here" for name in sorted(theirs.keys() - found["files"].keys())
                       if name.endswith(".safetensors")]


def compare(found, saved):
    problems = [] if found["revision"] == saved["revision"] else [f"revision {found['revision']}, recorded {saved['revision']}"]
    for name in sorted(found["files"].keys() | saved["files"].keys()):
        if name not in found["files"]:
            problems.append(f"{name}: missing")
        elif name not in saved["files"]:
            problems.append(f"{name}: not in the record")
        elif found["files"][name] != saved["files"][name]:
            problems.append(f"{name}: differs from the record")
    return problems


def main(arguments):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--hub", action="store_true")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--record", type=Path)
    action.add_argument("--check", type=Path)
    options = parser.parse_args(arguments)
    files, blobs, problems = inspect(options.snapshot)
    found = {"model": options.snapshot.parent.parent.name.removeprefix("models--").replace("--", "/"),
             "revision": options.snapshot.name, "files": files}
    if options.hub:
        problems += compare_hub(found, blobs, ask_hub(found["model"], found["revision"]))
    if options.check:
        problems += compare(found, json.loads(options.check.read_text(encoding="utf-8")))
    if problems:
        print(*(f"FAIL {problem}" for problem in problems), sep="\n")
        return 1
    if options.record:
        options.record.write_text(json.dumps(found, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(f"PASS {len(files)} files")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
