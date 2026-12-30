"""A local target for a hand-made security test, without Docker: Gateway and Console with sign-in on, vLLM and Prometheus faked.

    python scripts/attack_target.py        # prints the keys, runs until Ctrl+C, forgets everything

Everything listens on 127.0.0.1 only. There is no TLS proxy and no container here, so this says nothing about either.
"""
import asyncio
from hashlib import sha256
import os
from pathlib import Path
from secrets import token_urlsafe
import subprocess
import sys
import tempfile

from aiohttp import web
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import console.server  # noqa: E402
from gateway.app import create_app, load_config  # noqa: E402
from stress.mock_vllm import Knobs, app as mock_vllm  # noqa: E402

VLLM, GATEWAY, CONSOLE = 18000, 18001, 13001


class Prometheus:
    """The same made-up figures for two teams on every question, so that a leak between them would show."""
    label = "made-up data"

    async def instant(self, session, expr):
        return [{"metric": {"group": team, "alertname": f"Alert-{team}", "severity": "page"}, "value": [0, value]}
                for team, value in (("team-a", "11"), ("team-b", "77777"))]

    async def range(self, session, expr):
        return [{"values": [[0, "1"]]}]


async def main(folder):
    keys = {name: token_urlsafe(32) for name in ("team-a", "team-a revoked", "team-b", "console viewer", "console admin", "console team-a")}
    digest = {name: sha256(key.encode()).hexdigest() for name, key in keys.items()}
    config = yaml.safe_load((ROOT / "configs/gateway.yaml").read_text(encoding="utf-8"))
    config.update(auth="required", upstream_url=f"http://127.0.0.1:{VLLM}", slos_path=str(ROOT / "configs/slos.yaml"), default_max_tokens=256,
                  log_path=str(folder / "requests.jsonl"), policy_path="policy.yaml", group_limits={"team-a": 4}, tenants=[
                      {"name": "team-a", "keys": [{"id": "good", "sha256": digest["team-a"]},
                                                  {"id": "old", "sha256": digest["team-a revoked"], "revoked_at": "2026-01-01T00:00:00Z"}]},
                      {"name": "team-b", "keys": [{"id": "good", "sha256": digest["team-b"]}]}])
    (folder / "policy.yaml").write_text(yaml.safe_dump({"max_output_tokens": {"team-a": 64}}), encoding="utf-8")
    (folder / "gateway.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    (folder / "console-keys").write_text(f"viewer - {digest['console viewer']}\nadmin - {digest['console admin']}\n"
                                         f"operator team-a {digest['console team-a']}\n", encoding="utf-8")
    os.environ.update(OPS_AUDIT_LOG=str(folder / "gateway-audit.jsonl"), OPS_AUDIT_EVERY="1")
    gateway = create_app(load_config(folder / "gateway.yaml"))
    os.environ.update(OPS_AUDIT_LOG=str(folder / "console-audit.jsonl"), OPS_CONSOLE_KEYS_FILE=str(folder / "console-keys"))
    runners = []
    for app, port in ((mock_vllm(Knobs(latency=0.5)), VLLM), (gateway, GATEWAY), (console.server.create_app(Prometheus()), CONSOLE)):
        runners.append(web.AppRunner(app, access_log=None))
        await runners[-1].setup()
        await web.TCPSite(runners[-1], "127.0.0.1", port).start()
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    print(f"Commit {commit}\nGateway http://127.0.0.1:{GATEWAY}/v1/completions\nConsole http://127.0.0.1:{CONSOLE}/login\nLogs    {folder}\n"
          "team-a: 4 requests at once, 64 tokens per answer. team-b: no limit.\n\nKeys of this run. Keep them out of screenshots and files:")
    for name, key in keys.items():
        print(f"  {name:15} {key}")
    print("\nCtrl+C stops everything and deletes the logs.", flush=True)
    try:
        await asyncio.Event().wait()
    finally:
        for runner in runners:
            await runner.cleanup()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as name:
        try:
            asyncio.run(main(Path(name)))
        except KeyboardInterrupt:
            print("stopped")
