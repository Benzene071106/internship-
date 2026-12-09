"""Use an explicitly selected remote for queue provenance and publication."""
import os
import re


EXPECTED_URL = "https://github.com/Benzene071106/internship-"


def remote_name() -> str:
    name = os.environ.get("OPS_GIT_REMOTE", "origin")
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", name):
        raise ValueError("OPS_GIT_REMOTE must name a configured Git remote")
    return name


def verify_remote(git, name: str) -> str:
    fetch = git("remote", "get-url", "--all", name)
    push = git("remote", "get-url", "--push", "--all", name)
    if any(url.removesuffix(".git") != EXPECTED_URL for url in (fetch, push)):
        # An unexpected URL can contain credentials. Only print the expected URL.
        raise ValueError(f"Git remote {name} must fetch and push via {EXPECTED_URL}")
    return EXPECTED_URL
