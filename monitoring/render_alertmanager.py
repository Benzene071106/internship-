"""Render local Alertmanager receiver configuration without reading credentials."""
import argparse
from copy import deepcopy
import os
from pathlib import Path

import yaml


def render(base, *, watchdog_url_file=None, telegram_token_file=None, telegram_chat_id=None):
    config = deepcopy(base)
    routes = config["route"]["routes"]
    receivers = config["receivers"]
    if watchdog_url_file:
        heartbeat = next(receiver for receiver in receivers if receiver["name"] == "heartbeat")
        heartbeat["webhook_configs"] = [{"url_file": str(watchdog_url_file), "send_resolved": False}]
    if telegram_token_file or telegram_chat_id:
        if not telegram_token_file or not telegram_chat_id:
            raise ValueError("Set both OPS_TELEGRAM_TOKEN_FILE and OPS_TELEGRAM_CHAT_ID")
        chat_id = int(telegram_chat_id)
        if not -(2**63) <= chat_id < 2**63 or not chat_id:
            raise ValueError("Telegram chat ID must be a nonzero signed 64-bit integer")
        file = Path(telegram_token_file).expanduser()
        if not file.is_absolute():
            raise ValueError("Telegram token file needs an absolute path")
        incidents = next(receiver for receiver in receivers if receiver["name"] == "incidents")
        receivers.append({
            "name": "page-notifications",
            "webhook_configs": deepcopy(incidents["webhook_configs"]),
            "telegram_configs": [{"chat_id": chat_id, "bot_token_file": str(file), "parse_mode": ""}],
        })
        routes.append({"matchers": ['severity="page"'], "receiver": "page-notifications", "repeat_interval": "10m"})
    return config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--watchdog-url-file", type=Path)
    args = parser.parse_args()
    try:
        # Read configuration only. Alertmanager itself consumes the secret files.
        base = yaml.safe_load(args.base.read_text(encoding="utf-8"))
        config = render(base, watchdog_url_file=args.watchdog_url_file,
                        telegram_token_file=os.environ.get("OPS_TELEGRAM_TOKEN_FILE"),
                        telegram_chat_id=os.environ.get("OPS_TELEGRAM_CHAT_ID"))
    except (OSError, ValueError, yaml.YAMLError):
        parser.error("could not render Alertmanager configuration; check receiver settings")
    print(yaml.safe_dump(config, sort_keys=False), end="")


if __name__ == "__main__":
    main()
