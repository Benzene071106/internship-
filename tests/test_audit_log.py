import asyncio
from hashlib import sha256
import json
import os
from secrets import token_urlsafe
import subprocess
import sys

import pytest

from test_gateway_auth import gateway, post


def populate(path):
    from audit.log import append

    for actor in ("alpha", "beta", "gamma"):
        head = append(path, actor=actor, action="reload", target="gateway", outcome="ok")
    return head


def command(path, *args):
    return subprocess.run([sys.executable, "-m", "audit.verify", str(path), *args],
                          capture_output=True, text=True)


def test_clean_chain(tmp_path):
    path = tmp_path / "audit"
    head = populate(path)
    result = command(path, "--expect-head", head, "--expect-count", "3")
    assert result.returncode == 0, result.stdout
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert rows[-1]["hash"] == head and rows[-1]["prev_hash"] == rows[-2]["hash"]


@pytest.mark.parametrize("alter,line,reason", [
    ("edit", 2, "edited"),
    ("delete", 2, "deleted or reordered"),
    ("swap", 2, "deleted or reordered"),
    ("partial", 3, "truncated"),
])
def test_broken_chain(tmp_path, alter, line, reason):
    path = tmp_path / "audit"
    populate(path)
    rows = path.read_bytes().splitlines(keepends=True)
    if alter == "edit":
        rows[1] = rows[1].replace(b"beta", b"bXta")
    elif alter == "delete":
        del rows[1]
    elif alter == "swap":
        rows[1], rows[2] = rows[2], rows[1]
    else:
        rows[2] = rows[2][:-2]
    path.write_bytes(b"".join(rows))
    result = command(path)
    assert result.returncode == 1 and f"line {line}" in result.stdout
    assert reason in result.stdout


def test_tail_deletion_needs_checkpoint(tmp_path):
    path = tmp_path / "audit"
    head = populate(path)
    path.write_bytes(b"".join(path.read_bytes().splitlines(keepends=True)[:2]))
    assert command(path).returncode == 0
    result = command(path, "--expect-head", head, "--expect-count", "3")
    assert result.returncode == 1 and "line 3" in result.stdout
    assert command(path, "--expect-head", head).returncode == 1


@pytest.mark.parametrize("field", ["key", "token", "password", "digest"])
def test_secret_fields_rejected(tmp_path, field):
    from audit.log import append

    path = tmp_path / "audit"
    with pytest.raises(ValueError, match="audit fields"):
        append(path, actor="service", action="test", target="gateway", outcome="test",
               **{field: "private"})
    assert not path.exists()


def test_gateway_rejection_and_reload_log_only_safe_fields(tmp_path, monkeypatch):
    import gateway.app as app

    path = tmp_path / "audit"
    monkeypatch.setenv("OPS_AUDIT_LOG", str(path))
    monkeypatch.setattr(app, "AUTH_RELOAD_SECONDS", 0.03)
    keys = {tenant: token_urlsafe() for tenant in ("alpha", "beta")}
    wrong = token_urlsafe()

    async def run():
        async with gateway(tmp_path, keys) as (client, url, config, data):
            assert (await post(client, url, wrong))[0] == 401
            assert (await post(client, url, keys["alpha"], headers={"X-Group": "beta"}))[0] == 403
            assert path.is_file()
            config.write_text("tenants: [", encoding="utf-8")
            async with asyncio.timeout(4):
                while "failed" not in path.read_text(encoding="utf-8"):
                    await asyncio.sleep(0.02)
            replacement = config.with_suffix(".new")
            import yaml
            replacement.write_text(yaml.safe_dump(data), encoding="utf-8")
            replacement.replace(config)
            async with asyncio.timeout(4):
                while '"outcome":"ok"' not in path.read_text(encoding="utf-8"):
                    await asyncio.sleep(0.02)

    asyncio.run(run())
    contents = path.read_text(encoding="utf-8")
    for key in (*keys.values(), wrong):
        if key in contents or sha256(key.encode()).hexdigest() in contents:
            pytest.fail("Credential material leaked into the audit file", pytrace=False)
    rows = [json.loads(line) for line in contents.splitlines()]
    assert [row["outcome"] for row in rows if row["action"] == "auth_rejected"] == ["unknown", "group_mismatch"]
    assert all(row["actor"] in {"anonymous", "service"} for row in rows)
    assert command(path).returncode == 0
