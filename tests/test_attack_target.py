import json
from pathlib import Path
import subprocess
import sys
import threading
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]


def ask(key=None):
    headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})}
    request = urllib.request.Request("http://127.0.0.1:18001/v1/completions", json.dumps({"prompt": "x", "max_tokens": 2}).encode(), headers)
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=20) as response:
            return response.status
    except urllib.error.HTTPError as refused:
        return refused.code


def test_the_target_starts_refuses_a_stranger_and_serves_its_own_key():
    target = subprocess.Popen([sys.executable, ROOT / "scripts/attack_target.py"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, encoding="utf-8")
    limit = threading.Timer(90, target.kill)
    limit.start()
    try:
        lines = []
        for line in target.stdout:
            lines.append(line)
            if line.startswith("Ctrl+C"):
                break
        else:
            raise AssertionError("".join(lines))
        keys = {line[2:17].strip(): line[17:].strip() for line in lines if line.startswith("  ")}
        assert ask() == 401
        assert ask(keys["team-a revoked"]) == 401
        assert ask(keys["team-a"]) == 200
    finally:
        limit.cancel()
        target.kill()
        target.wait()
