import json
from pathlib import Path
import shutil
import subprocess

import pytest
import yaml

from monitoring import heartbeat_checker
from monitoring.render_alertmanager import render


ROOT = Path(__file__).resolve().parents[1]


def config():
    return yaml.safe_load((ROOT / "monitoring/alertmanager.yml").read_text(encoding="utf-8"))


def test_telegram_is_optional_and_only_pages(tmp_path):
    base = config()
    assert render(base) == base
    token = tmp_path / "token-file"
    # Rendering only emits a file reference, even if the file does not exist.
    generated = render(base, watchdog_url_file=tmp_path / "heartbeat-url",
                       telegram_token_file=str(token), telegram_chat_id="-123")
    watchdog, page = generated["route"]["routes"]
    assert watchdog["matchers"] == ['alertname="Watchdog"']
    assert page == {"receiver": "page-notifications", "repeat_interval": "10m", "matchers": ['severity="page"']}
    receivers = {receiver["name"]: receiver for receiver in generated["receivers"]}
    assert receivers["page-notifications"]["telegram_configs"] == [
        {"chat_id": -123, "bot_token_file": str(token), "parse_mode": ""}]
    assert receivers["page-notifications"]["webhook_configs"] == receivers["incidents"]["webhook_configs"]
    assert receivers["heartbeat"]["webhook_configs"][0]["send_resolved"] is False
    assert not token.exists()


@pytest.mark.parametrize("kwargs", [
    {"telegram_chat_id": "123"},
    {"telegram_token_file": "file"},
    {"telegram_token_file": "file", "telegram_chat_id": "0"},
])
def test_incomplete_telegram_config_rejected(kwargs):
    with pytest.raises(ValueError):
        render(config(), **kwargs)


def test_inhibition_contract_preserves_other_tenants_and_watchdog():
    rules = config()["inhibit_rules"]
    assert [(r["source_matchers"], r["target_matchers"], r["equal"]) for r in rules] == [
        (['alertname="GatewayTTFTBurn"', 'severity="page"'],
         ['alertname="GatewayTTFTBurn"', 'severity=~"ticket|info"'], ["alertname", "group"]),
        (['alertname="GatewayTTFTBurn"', 'severity="ticket"'],
         ['alertname="GatewayTTFTBurn"', 'severity="info"'], ["alertname", "group"]),
    ]


def heartbeat(received, status="firing", alertname="Watchdog"):
    return json.dumps({"received_ts": received,
                       "payload": {"alerts": [{"status": status, "labels": {"alertname": alertname}}]}}) + "\n"


@pytest.mark.parametrize(("contents", "now", "expected"), [
    (heartbeat(51), 80, None),
    (heartbeat(50) + heartbeat(65, "resolved"), 80, "Watchdog last received 30s ago"),
    (heartbeat(75, alertname="GatewayTTFTBurn"), 80, "No firing Watchdog receipt in capture"),
    (heartbeat(81), 80, "Watchdog receipt timestamp is invalid or in the future"),
    (heartbeat(60) + '{"received_ts":', 80, None),
])
def test_heartbeat_detects_stale_watchdog_receipts(tmp_path, contents, now, expected):
    path = tmp_path / "watchdog.jsonl"
    path.write_text(contents, encoding="utf-8")
    assert heartbeat_checker.check(path, now=now, timeout_s=30) == expected


def test_heartbeat_ignores_partial_utf8_record(tmp_path):
    path = tmp_path / "watchdog.jsonl"
    path.write_bytes(heartbeat(60).encode("utf-8") + b'{"note":"\xe2\x82')
    assert heartbeat_checker.check(path, now=80, timeout_s=30) is None

    with path.open("ab") as file:
        file.write(b"\n")
    assert heartbeat_checker.check(path, now=80, timeout_s=30) == "Watchdog capture could not be read"


def test_missing_heartbeat_cli_signals_failure(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["heartbeat_checker", "--capture", str(tmp_path / "missing"), "--minutes", "3"])
    assert heartbeat_checker.main() == 1
    assert "ALERT: Watchdog capture is missing" in capsys.readouterr().err


@pytest.mark.skipif(not shutil.which("amtool"), reason="amtool unavailable")
def test_amtool_checks_rendered_telegram_config(tmp_path):
    token = tmp_path / "dummy-token-file"
    token.write_text("synthetic-token", encoding="utf-8")
    path = tmp_path / "alertmanager.yml"
    path.write_text(yaml.safe_dump(render(config(), telegram_token_file=str(token), telegram_chat_id="-123")),
                    encoding="utf-8")
    subprocess.run(["amtool", "check-config", str(path)], check=True)
